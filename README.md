# Global deforestation check API

Send a plot polygon anywhere between 60°S and 80°N and two years. Get back how much tree cover was there, how much was lost, and where the satellite datasets disagree.

Free to call, no payment and no API key. One service, four ways in: a **website**, a **REST API**, an **MCP server** and **`/llms.txt`** for AI agents.

## Try it

- **Website (draw a plot):** https://deforestation-api.onrender.com/
- **API docs (every field, examples, errors):** https://deforestation-api.onrender.com/api-docs

```bash
curl -X POST https://deforestation-api.onrender.com/v1/check \
  -H 'Content-Type: application/json' \
  -d '{
    "geometry": {"type": "Polygon", "coordinates": [[
      [-62.80, -10.20], [-62.79, -10.20], [-62.79, -10.19],
      [-62.80, -10.19], [-62.80, -10.20]]]},
    "from_year": 2020,
    "to_year": 2025
  }'
```

Trimmed response (a ~122 ha plot in Rondonia, Brazil, canopy 30 percent):

```json
{
  "summary": "Hansen detected 2.1 ha of tree cover loss between 2020 and 2025 in this 122.0 ha area, 11.6 percent of the 18.4 ha of tree cover (canopy 30 percent or more) present at 2020. ... This is tree cover loss from satellite data, not a legal finding of deforestation, and it is not enough on its own for EUDR or other due diligence.",
  "from_year": 2020,
  "to_year": 2025,
  "min_canopy": 30,
  "area_ha": 121.965,
  "forest_ha_at_from_year": 18.371,
  "loss_ha_between": 2.134,
  "loss_ha_by_year": { "2022": 0.381, "2023": 0.152, "2024": 1.372, "2025": 0.229 },
  "datasets_disagree": null,
  "imagery": {
    "before": { "year": 2020, "available": true, "layer_id": "gibs_hls_s30", "resolution_m": 30,
                "suggested_date": "2020-08-01", "search_days": 15, "url_template": "https://gibs.earthdata.nasa.gov/wmts/...{date}.../{z}/{y}/{x}.png" },
    "after":  { "year": 2025, "available": true, "layer_id": "gibs_hls_s30", "resolution_m": 30,
                "suggested_date": "2025-08-01", "search_days": 15 },
    "years": ["... one entry per year ..."],
    "note": "..."
  }
}
```

The `imagery` block lists the NASA GIBS satellite tile templates and suggested dates for the before and after years (attribution and layer lists trimmed here). It is included in `/v1/check` only; `POST /v1/imagery` returns it for a geometry without running a check.

This example was produced with the comparison datasets switched off (`"baseline": "none"`, `"jrc_baseline": false`, and the other optional layers off), so `datasets_disagree` is `null`. On a default request the response also carries the WorldCover and EU JRC blocks, `datasets_disagree` becomes `true` or `false`, and `recent_activity` is added where available.

The live instance runs on a free host: the first request after it has been idle can take about a minute. See [the public instance](#public-instance-and-self-hosting) for its limits.

## What it tells you, and what it does not

**It tells you**

- The tree cover at the first year, the tree cover lost between the two years, and the loss by year (UMD/Hansen Global Forest Change v1.13, 2000 to 2025).
- A baseline from ESA WorldCover 2020 and the EU JRC 2020 forest map (the EUDR reference map), and a flag (`datasets_disagree`) when the datasets disagree about how much forest is there.
- Where available: a Natural Forests of the World 2020 plantation check, a Forest Typology (ForTy) v2 beta annual check, recent forest alerts and active fires for the same polygon.

**It does not tell you**

- It measures **tree cover loss**. It does **not** measure legal deforestation. Plantation harvest, fire and natural disturbance count as loss. Tree cover gain after 2000 is ignored.
- It is **not enough on its own for formal due diligence** such as EUDR. EUDR uses the FAO forest definition and the EU JRC 2020 forest map as reference. This API shows the JRC map next to Hansen (`jrc_gfc2020`) as a risk reference, not legal proof, and does not apply the FAO definition.
- **Biome caveats.** Hansen canopy is weak in dry savanna, tree crops and agroforestry, anywhere in the world. The forest number swings hard with the canopy threshold (see the [spot checks](#spot-checks-on-real-plots)). Check known plots before trusting a number, and do not read a single threshold as truth.
- **Canopy threshold (`min_canopy`, default 30).** It is the tree canopy closure, in percent, that a 30 m pixel needed in the year 2000 (Hansen `treecover2000`) to count as forest. Loss is counted only on pixels at or above it, so `forest_ha_2000`, `forest_ha_at_from_year` and `loss_ha_between` all change with it. Higher is stricter (only dense forest); lower also counts sparse tree cover, savanna and tree crops. 30 is the common default and other values such as 10 or 15 are used too; this API applies no legal definition. Pick one value, use it for every plot you compare, and say which you used. The map overlay on the web page is not filtered by canopy, and the result is gross tree cover loss, not deforestation. Real example from the spot checks below: in the Omo box forest at 2020 is 489 ha at canopy 10, 402 at 30 and 12 at 50.
- **Alerts are tropical only.** GFW integrated alerts cover 30N to 30S, RADD the humid tropical forests of South America, Central America, sub-Saharan Africa and Southeast Asia. Outside that, no alert source returns data, and the response says so instead of reporting zero.
- Polygon bounding boxes are capped at 1 degree per side (0.25 degree is the public default; the hosted instance at deforestation-api.onrender.com runs with 0.12 degree and one analysis at a time, because its free plan has 512 MB of memory).
- A fire or an alert is a hint, not proof.

## Every option and result field in plain words

The same wording is in the web form, `/api-docs`, `/openapi.json` and `/llms.txt` (one source, `deforestation_engine/optiondocs.py`).

### Options

| Option | What it is | When to change it | What it changes |
|---|---|---|---|
| `geometry` | The plot to check, as a GeoJSON Polygon or MultiPolygon in longitude, latitude order (EPSG:4326). | Draw it on the map or paste it; split a big area into pieces, because the bounding box may be at most 1 degree wide and tall (a public server may allow less) and latitudes must be between -60 and 80. | Everything in the result is measured inside this shape, so a loose outline pulls in neighbouring land and a tight one misses the edges. |
| `from_year` | The baseline year: loss is counted after it, so 2020 counts loss from 2021 on (2000 or later, and before to_year). | Set it to the year your question starts from, for example 2020 for the EUDR cut-off of 31 December 2020. | forest_ha_at_from_year (the forest still standing at that year) and loss_ha_between, which counts only years after it. |
| `to_year` | The last year to count loss in, at most 2025. | Lower it to ask what had happened by an earlier year; leave it at the latest year to see everything the data holds. | loss_ha_between, and which comparisons run: those built on 2020 maps are skipped when to_year is 2020 or earlier. The newest year is partial evidence. |
| `min_canopy` | The tree canopy percent a 30 m pixel needed in the year 2000 to count as forest (1 to 100, default 30). | Raise it to look at dense forest only, lower it (10 or 15) to count sparse cover, savanna and tree crops. Keep it the same across plots you compare. | forest_ha_2000, forest_ha_at_from_year and loss_ha_between, because loss is counted only on pixels at or above it. It is not a legal definition. |
| `baseline` | Compares Hansen forest with the ESA WorldCover 2020 tree cover map: "worldcover2020" (the default) or "none" to skip it. | Skip it for a faster answer or a big batch; keep it when you want to know whether a second, independent map agrees. | Adds the worldcover2020 block, datasets_disagree and disagreement_note. It is skipped on its own when to_year is 2020 or earlier, and asking for it explicitly then is an error (invalid_baseline). |
| `jrc_baseline` | Compares Hansen forest with the EU JRC Global Forest Cover 2020 map, the reference map for EUDR, on by default; false skips it. | Keep it for EUDR style screening; skip it for speed or when you only need the Hansen numbers. | Adds or removes the jrc_gfc2020 block (forest area on that map and Hansen loss after 2020 on and outside it). Skipped when to_year is 2020 or earlier. It is a risk reference, not legal proof. |
| `natural_forest_baseline` | Checks which Hansen forest is natural forest and which may be plantation or tree crop, using the Natural Forests of the World 2020 map; on by default, false skips it. | Keep it when plantations or tree crops are likely on the plot; skip it for speed. The operator can switch it off (licence terms unresolved), and then the block says so. | Adds or removes the natural_forest_2020 block, including the Hansen forest it does not call natural. Skipped when to_year is 2020 or earlier. |
| `forest_typology_baseline` | Adds the Forest Typology v2 BETA: area by forest type (primary, regenerating, planted, plantation, tree crops) in from_year and to_year; on by default, false skips it. | Keep it for a rough view of what kind of forest changed; skip it for speed. It is a beta with no published accuracy for the annual series and a class change is not validated change. | Adds or removes the forest_typology block. The years it reads are clamped into 2017 to 2025 and the block says when that happened. |
| `typology_years` | An optional list of years (2017 to 2025, at most 9, no repeats) for a year-by-year table of area per forest type. | Use it only when you want the whole series; by default only from_year and to_year are read. | Adds one column per year to forest_typology.area_ha_by_year. Each extra year is another set of tiles to read, so it is slower. |
| `recent_activity` | Adds forest alerts and active fires for the plot; on by default, false skips them. | Set it to false for a faster answer or a big batch, or when you only want the yearly Hansen numbers. On a public server these sources may be off anyway. | Adds or removes the recent_activity block. Alerts and fires are hints, not proof, and a block that is unavailable means unknown, not clean. |
| `alert_days` | How many days back to look for forest alerts (1 to 365, default 30). | Raise it to catch older alerts, lower it to see only the newest. | recent_activity.alerts: the alert area counted in the window (alert_ha_in_window). It does not change the yearly loss numbers. |
| `alert_source` | Which alert dataset to use: auto (the default), gfw_integrated_alerts, wur_radd_alerts or opera_dist_alert. | Leave it on auto; name one only to compare sources or to use the one that covers your region. | recent_activity.alert_source and the alerts block. With auto the first source that returns data is used: GFW integrated alerts, then RADD, then DIST-ALERT. Alerts exist for the tropics only. |
| `dist_days` | How many days back to look when DIST-ALERT is the alert source (1 to 90, default 30). | Only matters when DIST-ALERT is used, which is the last resort and unverified. | recent_activity.dist_alert: the window for its alert area. |
| `fires_days` | How many days back to look for active fires (1 to 10, default 7). | Raise it to see fires from further back, lower it to see only the latest. | recent_activity.fires: the count of detections inside the plot in the window. |
| `fires_source` | Which NASA FIRMS satellite source to read fires from (default VIIRS_NOAA21_NRT). | Leave it unset unless you need a specific sensor. | recent_activity.fires.source and the detections returned. Needs a FIRMS key on the server. |
| `geojson` | For a batch: a GeoJSON FeatureCollection of up to 50 Polygon, MultiPolygon or Point features. Send this or csv, not both. | Use it when you already have polygons for your plots; a Point becomes a circle or square (see shape and default_radius_m). | One result per feature, in the order sent. The feature id, or properties.id or name, becomes the plot id. One bad plot does not fail the others. |
| `csv` | For a batch: CSV text with columns id,lat,lon and an optional radius_m (latitude before longitude, header row optional), up to 50 rows. Send this or geojson, not both. | Use it when you have points such as farm gates or sample sites and no outlines. | Each row becomes a circle or square around the point, then one result per row. Rows that cannot be read are reported as failed plots. |
| `shape` | What a point becomes: a circle (radius_m is the radius) or a square (radius_m is half the side). | Match the real plot: a 100 m circle is about 3.1 ha, a 100 m square is 4 ha. | The area checked around each point, so area_ha and every hectare figure for it. |
| `default_radius_m` | The radius in metres used for a point that carries none (1 to 25000, default 100). | Set it to the typical size of your plots; a radius_m on a row or feature overrides it for that one. | The area checked around points without their own radius, so their hectare figures. |

### Result fields

| Field | What it means | What it does not mean |
|---|---|---|
| `summary` | A short paragraph you can quote: the loss, the forest it is measured against, and how the comparison map agrees. | A finding of deforestation or legality. It always ends with the due diligence caveat; quote it whole. |
| `area_ha` | The area of your polygon in hectares. | The area of forest. Most of a plot is often not forest. |
| `forest_ha_2000` | Hectares inside the plot whose tree canopy in the year 2000 was at least min_canopy percent. This is the starting forest. | The forest that exists today. Trees lost since, and trees that grew after 2000, are not reflected. |
| `forest_ha_at_from_year` | forest_ha_2000 minus the loss up to and including from_year: the forest left standing at your baseline year. | The forest on the ground at from_year in any other sense. It is Hansen's estimate, and tree cover gain after 2000 is ignored. |
| `loss_ha_between` | Hectares of that forest with tree cover loss detected after from_year, up to and including to_year. This is the headline number. | Proven deforestation. It counts plantation harvest, fire and storm damage too. 0 means none was detected in this dataset, not that nothing happened. |
| `loss_ha_by_year` | The same loss split by the year it was detected, keyed by year as a string. It covers every year since 2001, including years before from_year. | A total for your period: its sum is larger than loss_ha_between when it holds years up to from_year. A missing year means no loss detected, and the newest year is partial. |
| `sub_pixel_plot` | Present and true only when the plot is smaller than one 30 m pixel; forest and loss then come from the pixel it touches, scaled to the plot area. | A precise measurement. Treat it as a rough indication. It is absent for ordinary plots. |
| `datasets_disagree` | true when Hansen and ESA WorldCover forest at 2020 differ by more than half of the larger figure and by more than 1 ha; null when the comparison did not run. | A verdict on which map is right. It is a prompt to look at the plot before trusting the numbers. |
| `disagreement_note` | The reason in plain words when datasets_disagree is true, otherwise null. | An explanation of the cause. It states the two figures, not why they differ. |
| `worldcover2020` | The ESA WorldCover 2020 comparison: its tree cover, how much overlaps Hansen forest, and Hansen loss after 2020 on and outside it. | Ground truth. It is a 2020 snapshot at 10 m with different definitions and sensors. available: false means skipped or unreadable, not zero. |
| `jrc_gfc2020` | The EU JRC 2020 forest map (the EUDR reference map) compared with Hansen: JRC forest area and Hansen loss after 2020 on and outside it. | EUDR compliance or proof. It is a risk reference with known weak spots (smallholder oil palm, cocoa, coffee). It has its own disagreement flag that never changes the top level one. |
| `natural_forest_2020` | A model estimate of which Hansen forest is natural forest and which may be plantation or tree crop (hansen_forest_not_natural_ha_2020). | A finding that something is a plantation. It is a 2020 probability map, accuracy varies by region, and licence terms are unresolved. |
| `forest_typology` | A BETA forest type by year (primary, regenerating, planted, plantation, tree crops, other land) in from_year and to_year. | Validated change. A class change between two years can be model noise, and no accuracy is published for the annual series. |
| `recent_activity` | Forest alerts and active fires for the plot over the look-back windows, with the source used and the freshest alert date. | Proof of clearing, or of nothing. An alert or fire is a hint, alerts exist for the tropics only, and available: false means unknown, not clean. |
| `imagery` | Suggested layers, tile URLs and dry-season dates for a before and after satellite view (NASA GIBS, 30 m), plus the same suggestion for every year with coverage (imagery.years) so a page can step through any year, or a reason when a year has no imagery. | Evidence. Single-day images can be cloudy and 30 m cannot show small clearings. The loss numbers come from Hansen, not from these images. |
| `method` | What the numbers are and are not: dataset, forest definition, disagreement rules. | Optional reading. Quote it with the numbers. |

## Endpoints

All `POST` endpoints take a GeoJSON `Polygon` or `MultiPolygon` in lon/lat.

| Endpoint | What it does |
|---|---|
| `POST /v1/check` | One plot, two years. Hansen loss, baselines, disagreement flag, recent activity, plain-language `summary`. |
| `POST /v1/check-batch` | Many plots in one call (GeoJSON FeatureCollection or CSV of points). Up to 50 plots, 10 on the public instance. |
| `POST /v1/report` | A printable HTML or JSON report for one plot or a batch. |
| `POST /v1/imagery` | Just the satellite imagery suggestion for one polygon (NASA GIBS layers, tile URL templates, dry-season dates, `years`), the same block `/v1/check` returns as `imagery`. No tree cover reads, so it is fast; it still counts against the rate limit. The web page uses it for each plot of an uploaded batch. |
| `POST /v1/imagery-dates` | The nearest days with a less cloudy NASA HLS scene (Sentinel-2 and Landsat 8 and 9, 30 m) over one polygon, around a `date` (`window_days` 1 to 90, `max_cloud` 0 to 100, `limit` up to 20). Source: NASA CMR granule search (`HLSS30` and `HLSL30` v2.0, `cloud_cover` attribute, public, no key). Metadata only, no image is read. The cloud percentage is for the whole scene (roughly 110 km square), not for the plot, so treat the list as a shortlist. Same rate-limit bucket as `/v1/imagery`; a presented API key is authenticated and spends the same per-key bucket as its checks; runs in the light overlay slots; 502 `upstream_unavailable` if NASA does not answer in 10 seconds. The page uses it for its "Find less cloudy days" buttons. |
| `POST /v1/fires` | NASA FIRMS active fires inside a polygon, last 1 to 5 days. Needs a server-side key. |
| `POST /v1/dist-alerts` | NASA OPERA DIST-ALERT. **Unverified** against live data, needs an Earthdata login. |
| `GET /v1/overlays` | Tile URLs, dataset versions and credit text the website uses. |
| `GET /health` | Liveness check. |
| `GET /llms.txt` | Plain-text brief for AI agents. |
| `GET /openapi.json` | OpenAPI description. |
| `GET /api-docs` | Readable API documentation. |

The full reference for each endpoint is in the collapsible sections below and at `/api-docs`.

<details>
<summary><strong>POST /v1/check: request, the seven result blocks, recent_activity</strong></summary>

    {"geometry": {...}, "from_year": 2020, "to_year": 2025, "min_canopy": 30}

One response carries seven things:

1. **Hansen loss**: `area_ha`, `forest_ha_2000`, `forest_ha_at_from_year`, `loss_ha_between`, `loss_ha_by_year`. Tree cover loss, not legal deforestation.
2. **WorldCover baseline** (`worldcover2020`, on by default): ESA WorldCover 2020 tree cover (class 10) next to Hansen forest at 2020, how much they agree, and Hansen loss after 2020 inside and outside WorldCover forest. If WorldCover cannot be read, the block is `{"available": false, "reason": ...}` and the Hansen numbers are unaffected. Opt out with `"baseline": "none"` (or `null`). A default baseline is skipped when `to_year` is 2020 or earlier; asking for `"worldcover2020"` explicitly with such a `to_year` is a 422.
3. **Disagreement flag**: `datasets_disagree` and a plain-language `disagreement_note`. True when Hansen forest at 2020 (at your `min_canopy`) and WorldCover tree cover differ by more than 50 percent of the larger figure and by more than 1 ha. The rule is written in `method.disagreement_rule`. It is a warning to check the plot, not a verdict on which dataset is right. `null` when the baseline is off or unavailable.
4. **EU JRC GFC2020 baseline** (`jrc_gfc2020`, on by default): the EU JRC Global Forest Cover 2020 map (v4, about 9.3 m), the reference map for the EUDR 31 December 2020 cut-off. It gives `jrc_forest_ha_2020`, how it overlaps Hansen forest at 2020 (`both_forest_ha_2020`, `hansen_only_forest_ha_2020`, `jrc_only_forest_ha_2020`), and the key EUDR signal: Hansen loss after 2020 on JRC forest (`loss_ha_after_2020_on_jrc_forest`) and outside it (`loss_ha_after_2020_outside_jrc_forest`). The block has its own `datasets_disagree` and `disagreement_note` (same rule as WorldCover: more than 50 percent of the larger figure and more than 1 ha; it never changes the top-level `datasets_disagree`), the required `attribution`, and a `note` with JRC's known issues (forest overestimated in smallholder oil palm, cocoa agroforestry and coffee; plantations confused with forest; recent clearing may be missed; weaker in dry forest and steep slopes) and a plain "not legal proof, and no forest on it does not mean compliant". Opt out with `"jrc_baseline": false`. If the map cannot be read the block is `{"available": false, "reason": ...}` and the Hansen numbers are unaffected. Skipped when `to_year` is 2020 or earlier. Resolution: JRC pixels are 1/3 the size of Hansen pixels on the same grid, so a Hansen pixel counts as JRC forest when at least 5 of its 9 JRC pixels are forest, and forest area is the exact fraction. Small plots are read at full resolution; plots over about 0.25 degrees square are read with area averaging (`decimated_read: true`), which keeps totals close but makes the on/outside split approximate. The 38 GB file is read by window over HTTP, never downloaded; set `JRC_GFC2020_URL` to use a local copy. A cold read of a typical plot takes a few seconds, more for a 1 degree box (see the timing notes in the repository history).
5. **Natural Forests of the World 2020** (`natural_forest_2020`, on by default): the Google DeepMind and WRI 10 m probability map that separates natural forest from plantations and tree crops, the biggest weakness of Hansen and the JRC map. It gives `natural_forest_ha_2020` (probability 0.52 or more), how it overlaps Hansen forest at 2020 (`both_forest_ha_2020`), the Hansen forest at 2020 it does **not** call natural forest (`hansen_forest_not_natural_ha_2020` and `hansen_forest_not_natural_pct`: possibly plantation, tree crop or other land use, or a model miss, so a prompt to look at the plot and not a finding), `natural_only_forest_ha_2020`, and Hansen loss after 2020 on natural forest (`loss_ha_after_2020_on_natural_forest`) and outside it (`loss_ha_after_2020_outside_natural_forest`). The threshold is fixed at 0.52, the value the authors report as most accurate overall (92 percent in their global validation), and is reported as `threshold` and in `method.natural_forest`. Pixels the map has no data for are counted separately (`no_data_ha`, `hansen_forest_no_data_ha_2020`) and never as "not natural". It is a model-based probability map for 2020, accuracy varies by region (shaded cocoa and other tree crops and smallholder mosaics are hard cases), and it is not legal proof or an EUDR forest definition. Opt out with `"natural_forest_baseline": false`. If it cannot be read the block is `{"available": false, "reason": ...}` and the Hansen numbers are unaffected. Skipped when `to_year` is 2020 or earlier. The 330 GB of tiles (37,166 Cloud Optimized GeoTIFFs in the public bucket `gs://forest_typology/natural_forest_2020_v1_0`) are never downloaded: `deforestation_engine/natural_forest_index.json` says which tile holds a plot, and only the window it needs is read by range request and resampled from UTM to the Hansen grid. **Licence: UNRESOLVED.** The authors' README says both "openly available for research and non-commercial use" and CC-BY, the paper and the Figshare record say CC BY 4.0. Treat the layer as research and non-commercial use until the authors say otherwise. **Public hosting needs the licence clarified with the authors first**, see [DATA-LICENCES.md](DATA-LICENCES.md). Set `NATURAL_FOREST_ENABLED=false` in the server environment to switch the layer off (default on, for local use); the block then reports itself unavailable and nothing is read. Every block, report and `llms.txt` carries "Licence terms unresolved, see DATA-LICENCES.md".
6. **Forest Typology v2 beta** (`forest_typology`, on by default, `"forest_typology_baseline": false` skips it): the Nature Trace (Google DeepMind and WRI) annual 10 m forest type series, 2017 to 2025. It gives `area_ha_by_year` per class (primary forest, naturally regenerating forest, planted forest, plantation forest, tree crops and agroforestry, other land, plus `uncertain` and `no_data`) for `from_year` and `to_year`, a `transition` block (hectares that were natural forest, meaning primary or naturally regenerating, in the first year and are planted forest, plantation forest, tree crops or other land in the second, and the regrowth the other way), and `hansen_overlap` (Hansen forest and Hansen loss after the baseline year split by typology natural forest, the same idea as block 5 for any baseline year). "Natural forest replaced by plantation or farm" is **not a stored layer**: it is derived by comparing the class of each 10 m pixel in two years, and the block says so.
   - **How a pixel is classified.** The seven stored bands (band order and names from the mirror's STAC metadata, the TIFFs carry none: 1 PrimaryForestMature, 2 NaturallyRegeneratingForest, 3 PlantedForest, 4 PlantationForest, 5 TreeCropsAndAgroforestry, 6 OtherLand, 7 PrimaryForestRegrowing) hold probability times 250 and 255 is no data. Mature and regrowing primary forest are one class. A pixel gets the class with the highest score only if that score is at least 0.5 and no other class shares it; otherwise it is `uncertain`. Any band at no data makes the pixel `no_data`, and a gap is never read as "not forest". Other land is the stored band 6, not 250 minus the rest. The rule is fixed and not a request option.
   - **Years and cost.** `from_year` and `to_year` are clamped into 2017 to 2025 and the block reports `from_year_used`, `to_year_used` and whether they were clamped (if both land on the same year there is no transition). The default reads only those two years, so the cost is two tile sets. `"typology_years": [2017, 2020, 2025]` opts in to more years (at most 9, each 2017 to 2025, each one more tile set) and fills `area_ha_by_year`. `timings_s` reports the seconds spent reading and computing.
   - **Honesty fields in every block.** `beta: true`, `change_validated: false`, `licence_status: "UNVERIFIED at source"`, and a note with the known issues: no accuracy statement is published for the annual series (the 90.2 percent six-class and 94.8 percent natural-versus-other figures in the paper are for the 2020 map, v1), planted forest was the weakest class there (F1 58.2 percent), and a class change between two years is **not validated change**. It is not legal proof and not an EUDR forest definition. Switched off by the operator with `FOREST_TYPOLOGY_ENABLED=false` (read on every request), the block is `available: false` with the reason.
7. **Recent activity** (`recent_activity`, on by default), described next.
8. **Imagery suggestion** (`imagery`, `/v1/check` only): a layer, tile URL template, credit text and a dry-season date for a before and after satellite view at `from_year` and `to_year`, from NASA GIBS (HLS, 30 m), or `available: false` and a reason for a year before coverage. It is context for a person looking at the plot, not evidence: images can be cloudy and the loss numbers come from Hansen. Details under "The website" below.

#### recent_activity

    "recent_activity": {
      "alert_source": "gfw_integrated_alerts",      // or wur_radd_alerts, opera_dist_alert, null
      "alert_freshest_date": "2026-12-02",          // newest alert inside your polygon, null if none
      "alerts": { "dataset_version": "v20261212", "alert_ha_in_window": 0.079, "alert_ha_high_confidence_in_window": 0,
                  "alert_ha_any_date": 4.19, "area_freshest_alert_date": "2026-12-10", "pixel_size_m": 9.4, ... },
      "dist_alert": {...}, "fires": {...}
    }

- **Alert source is chosen per polygon by what returns data.** `alert_source: "auto"` (the default) tries `gfw_integrated_alerts` (GLAD-L, GLAD-S2 and RADD combined, daily, 30N to 30S), then `wur_radd_alerts` (RADD radar, humid tropics), then `opera_dist_alert` (NASA DIST-ALERT, needs an Earthdata login, so it is the last resort). The first source that returns data wins. Name one source to use only that one. The reasons the earlier sources were passed over are in `alerts.skipped_sources`.
- **"Returns data" means the source shows alerts somewhere in a coarse tile (about 150 km) around the polygon.** That tells the feed is live for the region. An empty area then reads as `alert_ha_in_window: 0` with a real `alerts` block. When no source returns data, `alert_source` is `null`, `alerts.available` is false and no hectare figure is given: no data is not "checked and clean".
- **Windows and freshness.** `alert_days` (default 30, 1 to 365) is the look-back window for the GFW sources. `alert_freshest_date` is the newest alert date inside the polygon; `alerts.area_freshest_alert_date` is the newest anywhere in the surrounding tile (proof the feed is current there); `alerts.dataset_content_date` is the dataset's own last-update date. `alerts.ha_in_window_by_system` (integrated only) splits the area by GLAD-L, GLAD-S2 and RADD.
- **Fires.** FIRMS fires (`fires_days`, default 7, max 10, source `fires_source`, default `VIIRS_NOAA21_NRT`). Needs a free `FIRMS_MAP_KEY`.
- **Fails soft.** With a missing key or a provider down, the block comes back with `available: false` and a `reason`, and the rest of the check is returned normally. Opt out with `"recent_activity": false`. `method.freshness` states how current each dataset is.

The Earthdata token and FIRMS key can live in the environment or the gitignored `.env`. A fire or an alert is a hint, not proof.

#### How the GFW alerts are read (and what is verified)

No key, no login: `GET https://data-api.globalforestwatch.org/dataset/<name>/latest` gives the newest version and its `content_date`, then the PNG tiles at `https://tiles.globalforestwatch.org/<name>/<version>/default/{z}/{x}/{y}.png` are fetched (zoom 14, about 10 m, dropping to a lower zoom for big polygons so a request never reads more than 36 tiles) and counted inside the polygon.

- **Verified.** The pixel encoding (`day = red * 255 + green`, days since 2014-12-31) matches GFW's own front-end decoder source (github.com/wri/gfw, `providers/datasets-provider/config.js`). Checked against live data on 2026-12-12: the oldest alert dates are 2019-01 in Africa and 2020-01 elsewhere, which are the documented archive starts; no date is later than the dataset's `content_date`; at zoom 14, 97 to 100 percent of RADD pixels carry the same day in the integrated set; where the dates differ they are almost all multiples of 12 days, the Sentinel-1 cadence. Decoding is tested on a real tile fixture, and I broke the decoder on purpose to confirm those tests fail.
- **Not verified.** The confidence rule (`blue >= 200` is high) and the per-system alpha bits come from GFW's decoder source only. I did not match any alert to a known clearing event on the ground or in imagery, so I cannot say how many alerts are real. Alert area is counted on web-map tiles, not the native grid, so it is approximate. GFW's terms for automated reads of the tile cache were not read (see `DATA-LICENCES.md`).
- **DIST-ALERT** (`/v1/dist-alerts`, and the last-resort alert source) stays **unverified**: the status code mapping and the date base are from the product spec from memory.

#### Alert coverage: where the alert layers returned data

Alerts are not limited to any country: you can send a plot anywhere between 60°S and 80°N. This is only a record of what the alert sources actually returned when I probed one coarse tile per region on 2026-12-12 with `scripts/alert_coverage.py` (re-run it for any location). The regions probed were the Amazon (Brazil, Peru), Colombia, Bolivia, Mexico, the Congo basin, West Africa (Cote d'Ivoire, Nigeria), Ethiopia, Madagascar, Southeast Asia, Papua New Guinea, India, Australia, Germany, Canada and Siberia. Nigeria was one of about twenty places, not a special case.

- **Both GFW integrated alerts and RADD returned recent data** (newest alert between late November and 10 December 2026) in every tropical region probed, except Colombia, where RADD's newest alert was from July 2026.
- **RADD returned nothing** for the Indian Western Ghats and Queensland, and GFW integrated alerts were sparse in Queensland.
- **Neither returned anything** for temperate and boreal sites (Germany, Canada, Siberia). The server then falls back to DIST-ALERT when it has an Earthdata token.
- Live runs through `/v1/check` on small plots in Rondonia, central Amazon, the Congo basin, Borneo, Cote d'Ivoire and northern Nigeria all picked `gfw_integrated_alerts`.
- Tropical places I did not probe are not claimed. A probe with no data means the tile showed no alerts at all; I cannot tell from here whether that is outside coverage or simply nothing flagged.

</details>

<details>
<summary><strong>POST /v1/check-batch: many plots in one call</strong></summary>

Many plots in one call, up to 50 (`MAX_BATCH_PLOTS`). Send **either** a GeoJSON FeatureCollection **or** a CSV of points. The same options as `/v1/check` (`from_year`, `to_year`, `min_canopy`, `baseline`, `recent_activity`, `alert_days` and the rest) apply to every plot.

    {"csv": "id,lat,lon,radius_m\nfarm-a,-10.195,-62.795,150\nfarm-b,4.20,9.50,200", "from_year": 2020, "recent_activity": false}

    {"geojson": {"type": "FeatureCollection", "features": [
      {"type": "Feature", "id": "block-1", "properties": {}, "geometry": {"type": "Polygon", "coordinates": [...]}},
      {"type": "Feature", "properties": {"name": "gate", "radius_m": 80}, "geometry": {"type": "Point", "coordinates": [7.0, 6.0]}}]}}

- **Input.** CSV columns are `id,lat,lon` with an optional `radius_m`, latitude before longitude, header row optional (a header may reorder columns). In GeoJSON, Polygon and MultiPolygon features are used as drawn, and Point features (and CSV rows) become a **circle** of `radius_m` metres, or a **square** with half side `radius_m` when `shape` is `"square"`. The default radius is 100 m (`default_radius_m`). The plot id is the feature `id`, or `properties.id`, `properties.name`, or `plot-N`; duplicate ids get `-2`, `-3`. Each plot must pass the same validation as a single check (valid polygon, inside 60S to 80N, bounding box at most 1 degree).
- **Output.** `plots` holds one row per submitted plot, in order: `{"id", "ok": true, "geometry", "input", "result": {...the full /v1/check result without the shared method block}}` or `{"id", "ok": false, "error": {code, message, hint}}`. **One bad plot never fails the batch**: it is reported on its own row. `summary` combines the plots that were checked: `plots_checked`, `plots_failed`, `plots_with_loss`, `plots_datasets_disagree` (and `plots_datasets_comparison_unavailable`), `total_loss_ha`, `total_area_ha`. `summary_text` is a quotable paragraph with the same caveats as a single check. Overlapping plots are counted twice in the totals.
- **Limits.** A batch of n plots counts as n requests against the per-IP rate limit, the same as n single checks, and never more than the whole per-minute limit so a batch that is allowed at all can be sent once the window is empty (a batch is refused whole with 429 if it does not fit). **Accounting rule, the same for every endpoint:** a hit is taken when a request gets past the rate-limit check, and it is never given back. A request refused by that check (window full) takes nothing and runs nothing. A batch or batch report is costed from a cheap row or feature count before it is parsed: more than the plot limit is a 422 right away, a batch that does not fit the remaining window is a 429 for the whole batch, and in both cases nothing is parsed, no plot is half counted, and the one base hit stays taken, so a caller that keeps sending oversized, invalid or refused batches fills its own window and is then refused up front. An invalid request (422) costs the one base hit, like an invalid single check. Plots that fail inside an accepted batch (for example `server_busy`) still cost their hit, as a refused single check does, and a report served from the short cache costs one hit because no analysis ran. Each client may also have at most `MAX_INFLIGHT_PER_IP` (default 2, never above half of `MAX_CONCURRENT`) analyses running at once; more get 429 `too_many_concurrent` with `Retry-After`, and a batch plot that hits it is retried twice like a busy server. Plots run `BATCH_CONCURRENCY` (default 2) at a time under the same server-wide concurrency cap and per-plot timeouts as `/v1/check`; a plot the server was too busy to take is retried twice, then reported as `server_busy`. Plots not started within `BATCH_TIMEOUT_S` (default 600) are reported as `timeout`. In public mode that window is capped by the plot count, 30 s plus 10 s per plot (130 s for the 10-plot maximum), and `BATCH_TIMEOUT_S` can only lower it; a plot that has already started still ends within `REQUEST_TIMEOUT_S`. A large batch with recent activity can take many minutes, so set `recent_activity` to `false` when you only need the loss numbers. More than 50 plots is a 422 `too_many_plots`.

The drawing page has an upload box for this: pick a GeoJSON or CSV file, get the combined result, a results table, the plots drawn on the map and a CSV download of the table. The MCP tool `check_many` does the same for agents.

</details>

<details>
<summary><strong>POST /v1/report: printable report for one plot or a batch</strong></summary>

A downloadable report for one plot or a batch. The body is a `/v1/check` body (`geometry`) or a `/v1/check-batch` body (`geojson` or `csv`), plus `format`:

    {"geometry": {...}, "from_year": 2020, "to_year": 2025, "format": "html"}

- **`"format": "json"`** (default) is the full report document, versioned by `report_version` (now `1.0`; it changes only when a field is removed or changes meaning, new fields can appear in any version). It holds `generated_at` and `analysis_computed_at`, the `request` options, every plot with its `geometry` and `geometry_facts` (vertices, bounding box, centroid), the full `result` (years, loss, loss by year, the WorldCover comparison and the `datasets_disagree` warning, `recent_activity` with its alert source and freshest dates, fires), the batch `summary`, `data_used` (the datasets that actually contributed, with the data version each reported, licence, attribution and URL), `method`, `caveats` and `eudr_note`.
- **`"format": "html"`** is the same content as one printable page. No scripts, fonts, images or network calls, a Content-Security-Policy that forbids them, and a print stylesheet: open it, use the browser's Print command and choose Save as PDF. Plot ids come from your file, so every dynamic string is HTML-escaped (tested).
- The report always says, near the top, that it is **not sufficient alone for EUDR**, and the caveats repeat that this is tree cover loss, not legal deforestation, and that alerts are hints.
- **The server computes the numbers, never the caller.** A report is not built from results a client sends back, so it cannot be forged by editing numbers. To avoid running the check twice when you press the button after a check, the same request (any format) made within `REPORT_CACHE_TTL_S` (default 600 s) reuses the earlier result; `analysis_computed_at` tells you when it actually ran. The cache key is the whole request (every plot and every option the caller set) plus the server switches that decide which data blocks exist, so another caller's plots or options never match; reports hold no per-caller data. A report in which any plot failed for a transient reason (`server_busy`, `too_many_concurrent`, `timeout`, `http_error`) is not cached. A batch report counts toward the rate limit like `/v1/check-batch`.

The result panel and the batch panel on the drawing page have **Download report (printable)** and **Report as JSON** buttons that call this endpoint with the same inputs.

</details>

<details>
<summary><strong>POST /v1/fires and POST /v1/dist-alerts</strong></summary>

#### POST /v1/fires

    {"geometry": {...}, "days": 5}

NASA FIRMS active fire detections inside the polygon for the last 1 to 5 days (the FIRMS area API allows 1 to 5). Needs a free MAP_KEY in `FIRMS_MAP_KEY` (env or a gitignored `.env`). The default source is `VIIRS_NOAA21_NRT`, because `VIIRS_SNPP_NRT` stopped updating on 2026-11-02; override with `FIRMS_SOURCE`. A fire is a hint, not proof of clearing.

#### POST /v1/dist-alerts (UNVERIFIED against live data)

    {"geometry": {...}, "days": 30}

NASA OPERA DIST-ALERT (HLS, 30 m, updated within days). Searching granules is public, but the data files need an Earthdata login (checked: an anonymous request is redirected to the login page). The code reads credentials from `EARTHDATA_TOKEN` or a `urs.earthdata.nasa.gov` entry in `~/.netrc`, and answers 503 with instructions when neither is set. It is tested against a fake reader, plus live runs that returned granules and dates (the numbers were not checked against any ground data). The status code mapping and the date base are taken from the product spec from memory and are not verified. Adjacent granules overlap, so hectares near a tile edge can be counted twice. Because the GFW sources need no login, DIST-ALERT is now only the last resort inside `/v1/check`.

To enable it, as the account owner:

1. Log in at https://urs.earthdata.nasa.gov, open Generate Token, and export it before starting the server: `export EARTHDATA_TOKEN=...`. Or add a line `machine urs.earthdata.nasa.gov login <username> password <password>` to `~/.netrc` and `chmod 600 ~/.netrc`.
2. Call the endpoint on a plot you know and compare against the GFW map before trusting it.

</details>

<details>
<summary><strong>The website: satellite imagery and overlays</strong></summary>

There is a drawing page at `/` (draw or paste a polygon, pick years, see the numbers and a loss chart, and which alert source answered and how fresh it is).

The layers button on the map switches the basemap between the street map and NASA GIBS satellite imagery (VIIRS NOAA-21 and MODIS Aqua daily true colour at about 250 m, and Sentinel-2 and Landsat at 30 m through NASA HLS, which is patchy: only some dates and places have a tile), and toggles two overlays on top: **tree cover loss** (Hansen/UMD, painted for the years in the form) and **forest alerts** (GFW integrated alerts or RADD, last N days). The tiles are loaded by the browser straight from NASA and Global Forest Watch. Overlay tiles are encoded data, not pictures, so the page decodes them on a canvas (`web/overlays.js`). `GET /v1/overlays` returns the tile URLs, dataset versions and credit text the page uses.

**Before and after imagery.** After a check the page offers a before and after satellite view for `from_year` and `to_year`: two date pickers (editable), a swipe slider and a date label per side, using only NASA GIBS. The `imagery` block of `POST /v1/check` says which layer to use, the tile URL template (the same URLs as `/v1/overlays`), the credit text and a suggested date, chosen from the latitude of the plot centre: above 23.5 N mid July, 0 to 23.5 N 1 February, 23.5 S to 0 1 August, below 23.5 S mid January (local dry or leaf-on season; near the equator there is no reliable dry season). Layers: HLS Sentinel-2 (`gibs_hls_s30`) from 2016, HLS Landsat (`gibs_hls_l30`) from 2013-03-22; an earlier year returns `available: false` with the reason ("no 30 m imagery before 2013-03-22"), and when this year's season has not happened yet the newest available date is used. Each layer has a tile on only some days at any spot (2 to 14 of 30 in the samples we checked), so the page looks up to 15 days either side of the suggestion for a day that has one. Be honest about what it is: single-day images can be cloudy, each day covers only part of the map, 30 m cannot show small clearings, and the tree cover loss numbers are measured from the Hansen data, not from these images. The API fetches, renders and stores no image. The `imagery` block is left out of `/v1/check-batch` and `/v1/report` to keep them small. The block also lists `years` (the same suggestion, layer and date, for every year with coverage, oldest first, years without coverage left out), the `layers` those years use (tile URLs once, not per year) and `search_days`, so the page can offer a **year dropdown and a year slider** that stay in sync and step through any year, and a year dropdown on each before and after side so any two years can be compared. The date pickers stay for fine adjustment, the 15-day tile search still applies, and when no tile is found the page says "no tile found within 15 days of <date>, try another date". **Compare years side by side:** a button in the same box opens a panel over the page with 2, 3 or 4 small maps (default 3, years spread evenly from `from_year` to `to_year`, each editable), each with its own year dropdown, an editable date and a "Year YYYY: date" label, all sharing centre and zoom so panning or zooming one moves them all, with the plot outline drawn on each. Each pane runs the same 15-day tile search and says "no tile found within 15 days of <date>, try another date" when it finds none; at most 6 tile probes run at once so four panes do not hammer GIBS. The panel has a Full width toggle, "Back to swipe" and Close (Escape works too); the grid is one column on a narrow screen and up to four on a wide one, at least 260 px tall per pane. It needs no API change and no new dependency. **Batch uploads get it too:** every row of the batch results table has a "Compare imagery" button that zooms to that plot, highlights its outline and opens the same box (swipe, year controls, compare panel) for it, using `POST /v1/imagery` (the batch response itself leaves `imagery` out). Another row replaces the box and Clear removes it. One source of truth: the page derives nothing itself, it reads `imagery.years`. Pure helpers are in `web/imagery.js`, the date and season logic in `deforestation_engine/imagery.py`.

**About view, pane layers and less cloudy days.** The **About** button (next to the title, and beside the side-panel toggle so it works with the panel collapsed) opens a full-height dialog with a short section nav: What it does, Where it works (why the 60S to 80N limit exists, the `422 out_of_coverage` answer outside it, which regions it affects), Data and licences, Limits and what a result means, How to read a result, API and agents. Escape closes it, focus returns to the button, and `/#about-where` style links open a section directly. Each Compare pane has the same layers control as the main map (its own year of HLS imagery selected, Street map, the other satellite layers drawn for the pane's date, and tree cover loss and alert overlays where the server offers them); every choice is built only when picked, so a pane starts with one imagery layer and nothing else. **Find less cloudy days** (single before and after view, the year step view and each Compare pane's **Clearer days**) asks `POST /v1/imagery-dates` for the nearest days with a low-cloud HLS scene and loads the one you click, from the Sentinel-2 or Landsat layer that scene belongs to. The cloud percentage is for the whole scene (roughly 110 km square), not the plot, and the page says so.

Limits you should know. Imagery is coarse and cloudy, so it shows landscape, not single plots. The loss overlay is not filtered by canopy density (it shows loss wherever there was tree cover in 2000), so it can show more than the numbers count at your `min_canopy`. Alerts cover the tropics only and a blank alert layer is not a clean result. Licence checks for every imagery source, including the ones rejected, are in `DATA-LICENCES.md`.

</details>

## Public instance and self-hosting

| | Public instance | Self-hosted |
|---|---|---|
| Where | https://deforestation-api.onrender.com (Render free tier) | your machine or container host |
| Mode | `PUBLIC_MODE=true` | local run: off. Docker image: on by default (`-e PUBLIC_MODE=false` turns it off) |
| Rate limit | 10 requests per minute per client | 30 per minute (tunable) |
| Plots per batch | 10 | 50 (tunable) |
| Polygon size | bounding box sides up to 0.25 degree | up to 1 degree (tunable) |
| Natural Forests and Forest Typology layers | off by default; on at the official public instance by operator opt-in (`PUBLIC_ALLOW_NATURAL_FOREST`, `PUBLIC_ALLOW_FOREST_TYPOLOGY`), licences unresolved or unverified | on |
| Alerts and fires | off, until licences or keys allow | on (fires need a free FIRMS key, DIST-ALERT an Earthdata login) |
| Cold start | the first request after idle can take about a minute | none |

The public instance leaves on Hansen tree cover loss, ESA WorldCover, the EU JRC map and NASA GIBS imagery, and by operator decision (2026-12-14, until stated otherwise) also Natural Forests of the World and Forest Typology, whose licences are unresolved or unverified. The exact list of what public mode switches off and why is in [Public mode](#public-mode-exactly-what-it-does) and in [DATA-LICENCES.md](DATA-LICENCES.md).

> **Licence notice: Natural Forests of the World 2020 layer.** Its licence terms are **unresolved** (the authors' README says both "research and non-commercial use" and CC-BY). It is on by default for local use. **Public hosting needs the licence clarified with the authors first**; until then a public instance (`PUBLIC_MODE=true`) keeps it off unless the operator opts in with `PUBLIC_ALLOW_NATURAL_FOREST=true`. The official public instance has opted in, knowingly accepting the licence risk, until stated otherwise. Details and the exact wording: [DATA-LICENCES.md](DATA-LICENCES.md).

> **Licence and status notice: Forest Typology (ForTy) v2 beta layer.** It is a **BETA**, no accuracy statement is published for the annual series, and its licence is **UNVERIFIED at source** (Google says only "open license"; the only licence text is a third-party mirror's metadata). It is on by default for local use. **Before public hosting, verify the licence with the producer**; a public instance (`PUBLIC_MODE=true`) keeps it off unless the operator opts in with `PUBLIC_ALLOW_FOREST_TYPOLOGY=true`. The official public instance has opted in, knowingly accepting that risk, until stated otherwise. Details: [DATA-LICENCES.md](DATA-LICENCES.md).

### Run locally

    python3 -m venv .venv && .venv/bin/pip install -r requirements.txt
    .venv/bin/uvicorn deforestation_engine.main:app --port 8099
    open http://127.0.0.1:8099/
    .venv/bin/python -m pytest

### Check thousands of plots in one run

`scripts/bulk_check.py` sends a GeoJSON FeatureCollection (Polygon, MultiPolygon or Point features) or a CSV (`id,lat,lon,radius_m`) to `POST /v1/check-batch` in small chunks and writes `<out>.jsonl` (the full result per plot, what `--resume` reads) and `<out>.csv` (headline numbers per plot, with `--keep` properties as `prop_<name>`). It uses only the Python standard library. Start a local server first; the script refuses a URL that is not this machine unless you pass `--allow-remote`, so a private plot file is not sent to a host by accident.

    python3 scripts/bulk_check.py plots.geojson --id-field field_2 --keep field_1 --out results/run1
    python3 scripts/bulk_check.py plots.geojson --id-field field_2 --limit 20 --out results/sample   # try 20 first
    python3 scripts/bulk_check.py plots.geojson --id-field field_2 --out results/run1 --resume        # after a stop

A local server takes up to 50 plots a call and 30 plots a minute by default (`RATE_LIMIT_PER_MIN` raises it). Plots that failed are retried by `--resume`; plots already answered ok are not sent again. `--fast` skips recent alerts and the forest typology layer. `python3 scripts/bulk_check.py --help` lists every option.

### Run with Docker

    docker build -t deforestation-api .
    docker run --rm -p 7860:7860 deforestation-api
    # optional server-side keys, passed at run time and never echoed by the API:
    docker run --rm -p 7860:7860 -e FIRMS_MAP_KEY=... -e EARTHDATA_TOKEN=... deforestation-api

The image sets `PUBLIC_MODE=true` so a container starts with the safe switches (it is not a security guarantee: read what it leaves on). Pass `-e PUBLIC_MODE=false` for a private copy that behaves like a local run. On an ARM machine build with `docker build --platform linux/amd64 .` (the hash lock targets x86_64).

### Deploy on Render (free)

`render.yaml` in the repo describes the service: in Render choose New, Blueprint, connect this GitHub repo, and set `PUBLIC_BASE_URL` to the URL it gives you. It starts in public mode. The free web service needs no payment method.

### Environment variables

| Variable | Default | Meaning |
|---|---|---|
| `PORT` | 7860 | Port the container listens on |
| `PUBLIC_MODE` | `true` in the image, off otherwise | The public switch above |
| `BASEMAP_URL` | OpenFreeMap vector style in public mode, OpenStreetMap otherwise | Leaflet raster tile URL template, for example `https://tiles.example.org/{z}/{x}/{y}.png`; overrides either default |
| `BASEMAP_ATTRIBUTION` | empty | Credit text for that provider, shown on the map. The map writes it into the page as HTML, so the server cuts it down first: plain text and `<a href="https://...">` links only (http or https; every other tag, every attribute but `href`, script and style content are dropped, and `rel="noopener noreferrer"` is set on each link). The built-in OpenFreeMap and OpenStreetMap credits keep their links |
| `CORS_ORIGINS` | none in public mode, `*` otherwise | Comma separated allowed origins |
| `RATE_LIMIT_PER_MIN` | 10 public, 30 otherwise | Requests per minute per IP; a batch counts as one per plot (capped at this limit) |
| `IMAGERY_RATE_LIMIT_PER_MIN` | 60 public, 180 otherwise | Requests per minute per IP for `POST /v1/imagery` and `POST /v1/imagery-dates` only. Its own bucket, so a full batch never blocks Compare imagery and imagery never spends check hits |
| `MAX_SIDE_DEG` | 0.25 public, 1.0 otherwise | Largest polygon bounding box side, in degrees |
| `MAX_BATCH_PLOTS` | 10 public, 50 otherwise | Plots per batch or report request |
| `MAX_BODY_BYTES` | 262144 public, no cap otherwise | Largest request body |
| `PUBLIC_BASE_URL` | unset | Absolute URL of this server, for example `https://deforestation.example.org`, used for the links in `/llms.txt` and `/.well-known/api-catalog`. Unset: the `Host` header is used only if it looks like a host name, else the links are relative |
| `TRUST_PROXY` | off | Set to `1` only when your own proxy sits in front, so limits see the real client IP instead of the proxy's. Read the next two rows before turning it on |
| `TRUSTED_PROXY_HOPS` | 1 | How many proxies you run in front of the app. The client IP is the Nth entry of `X-Forwarded-For` counted from the RIGHT, because each proxy appends the address it saw and everything to the left is written by the caller. A header with fewer entries, or an entry that is not an IP address, falls back to the socket peer (so everyone behind the proxy shares one bucket: fail closed) |
| `CLIENT_IP_HEADER` | unset | Optional name of a header your platform sets to the client IP and overwrites if a caller sends it (for example `Fly-Client-IP`). Used only with `TRUST_PROXY=1`, checked before `X-Forwarded-For`; an invalid value is ignored. Leave unset unless the platform documents that it replaces the header |
| `RECENT_TIMEOUT_S` | 30 | Seconds the recent-activity lookup (fires, alerts) may take before it is marked unavailable |
| `HANSEN_ATTEMPT_S` | 40 | Seconds for one try at the core Hansen read (retried once) |
| `LAYER_DEADLINE_S` | 25 | Seconds each comparison layer (WorldCover, JRC, natural forest, typology) may take, all in parallel |
| `MAX_INFLIGHT_PER_IP` | 2 | Analyses one client may have running at once, never above half of `MAX_CONCURRENT`; more get 429 `too_many_concurrent` with `Retry-After` |
| `KEYS_DB_PATH` | `data/keys.db` | sqlite file of the API key store (hashes, credits, Paystack references). It must live on a disk that survives restarts |
| `KEYS_DATABASE_URL` | unset | libpq connection string of a Postgres for the key store; when set it replaces sqlite (secret, set it in the host dashboard, never in a file). See "Postgres key store" below |
| `KEY_RATE_LIMIT_PER_MIN` | 120 | Requests per minute per API key (its own bucket; a keyed request does not spend the per-IP limit) |
| `KEY_FAIL_LIMIT_PER_MIN` | 20 | Failed key lookups per minute per client address before its lookups are confined to a small 2-thread lane (valid keys are still served) |
| `KEYED_MAX_BATCH_PLOTS` | 50 | Plots per batch or report request for a request with a valid key |
| `BILLING_ENABLED` | false | `true` switches on the Paystack routes under `/v1/billing/` (they answer 404 while it is off) |
| `PAYSTACK_SECRET_KEY` | unset | Paystack secret key, read from the environment only; also signs and verifies the webhook |
| `BILLING_PACKS` | unset (no packs) | JSON list of credit packs, `[{"id":"...","credits":N,"amount_ngn":N}]`, amounts in whole naira. No packs ship with the code |
| `BILLING_CALLBACK_URL` | unset | Where Paystack sends the buyer after paying (the page that POSTs to `/v1/billing/claim`) |
| `BILLING_BUY_URL` | `PUBLIC_BASE_URL` + `/v1/billing/packs` | The `buy_url` shown in a 402 |
| `PUBLIC_ALLOW_SHARED_KEYS` | false | Public mode only: allow FIRMS fires and DIST-ALERT, which use this server's own NASA credentials |
| `PUBLIC_ALLOW_GFW` | false | Public mode only: allow reads of Global Forest Watch tiles (alert checks, loss and alert overlays) |
| `PUBLIC_ALLOW_NATURAL_FOREST` | false | Public mode only: allow the Natural Forests of the World check (licence unresolved). `NATURAL_FOREST_ENABLED=false` still switches it off |
| `PUBLIC_ALLOW_FOREST_TYPOLOGY` | false | Public mode only: allow the Forest Typology v2 beta check (licence unverified). `FOREST_TYPOLOGY_ENABLED=false` still switches it off |
| `FIRMS_MAP_KEY` | unset | Optional, NASA FIRMS fires |
| `EARTHDATA_TOKEN` | unset | Optional, DIST-ALERT last-resort alerts |
| `GFW_API_KEY` | unset | Not read by this version: the GFW sources used here need no key, so setting it does nothing |
| `WEB_DIR` | `web/` in a checkout; the Docker image sets `/app/web` | Folder served at `/` (the drawing page needs `index.html` in it). Unset and not in a checkout, no page is mounted and only the API answers |
| `HANSEN_CACHE_MAX_MB` | 4096 | Cap on the local tile cache; `HANSEN_AUTOCACHE=0` turns the cache off |

<details>
<summary><strong>Speed: local Hansen tile cache</strong></summary>

The public Hansen tiles are striped GeoTIFFs, so reading them live over HTTP is slow. The server therefore keeps a local cache of tiled, compressed Cloud Optimized GeoTIFFs in `HANSEN_CACHE` (default `data/hansen`, gitignored).

- **Cache on first use.** The first request for a tile that is not cached is answered over plain HTTP, exactly as before. The server also queues that tile for a background download and conversion, so the next request for that area is fast. One tile is a pair of files, about 0.3 to 1 GB downloaded per tile. Any failure (full disk, unwritable folder, network fault) is logged and the server just keeps using HTTP. A tile that failed is not retried for 15 minutes.
- **Bounded.** `HANSEN_CACHE_MAX_MB` (default 4096) caps the cache folder. When a new tile would not fit, it is not downloaded. Nothing is ever evicted, so a full cache stops growing instead of deleting tiles you fetched on purpose. `HANSEN_AUTOCACHE=0` turns the feature off.
- **Pre-fetch.** `scripts/fetch_tiles.py` warms the cache ahead of time for any tiles, by name or by bounding box. Hansen tiles are 10 by 10 degrees, named by the upper-left corner:

      .venv/bin/python -I scripts/fetch_tiles.py --tiles 10S_070W 10N_110E --workers 8
      .venv/bin/python -I scripts/fetch_tiles.py --bbox -63 -11 -62 -10     # minx miny maxx maxy, lon/lat
      .venv/bin/python -I scripts/fetch_tiles.py --bbox 95 -6 120 8 --dry-run   # just list the tiles

`HANSEN_BASE` and `HANSEN_NAME` still point the fallback at another folder or mirror (a local folder is read as is and is never auto-cached).

Measured on a 2 km plot in northern Nigeria (bbox 9.99,8.00,10.01,8.02, two tiles), same machine, same day:

| Reads | Seconds |
|---|---|
| Live over HTTP, no cache | 19.3 s (an earlier run on a slower connection took about 98 s) |
| Local COG cache | 0.1 s (same numbers) |

</details>

<details id="public-mode-exactly-what-it-does">
<summary><strong>Public mode: exactly what it does</strong></summary>

`PUBLIC_MODE=true` (default off outside the image).

*Switched off by default*

- **Natural Forests of the World and Forest Typology** (licence unresolved or unverified). A caller cannot switch them on. Unless the operator opts in with `PUBLIC_ALLOW_NATURAL_FOREST=true` and `PUBLIC_ALLOW_FOREST_TYPOLOGY=true`, their blocks come back `available: false` with the reason "disabled in public mode until licence terms are confirmed (operator opt-in: PUBLIC_ALLOW_...=true), see DATA-LICENCES.md", nothing is read for them, and the web page hides their checkboxes. The rule once allowed: a layer is on when public mode allows it AND `NATURAL_FOREST_ENABLED` / `FOREST_TYPOLOGY_ENABLED` is not false, so those two stay the operator's kill switch. The official public instance has opted in (render.yaml), accepting the licence risk; your own deployment stays off until you set them. Every block still prints its licence line ("Licence terms unresolved" or "Licence UNVERIFIED at source").
- **The shared-key paths: NASA FIRMS fires and OPERA DIST-ALERT.** They spend the operator's own `FIRMS_MAP_KEY` and Earthdata credentials, which DATA-LICENCES.md says not to hand to third parties. `/v1/fires` and `/v1/dist-alerts` answer 403 `disabled_in_public_mode`, and nothing is requested from NASA. Opt in with `PUBLIC_ALLOW_SHARED_KEYS=true` once you are sure your use is allowed.
- **Everything read from Global Forest Watch tiles** (the GFW integrated and RADD alert checks, and the tree cover loss and alert map overlays), because GFW states no usage terms for its tiles. `/v1/overlays` then lists only the NASA GIBS imagery. Opt in with `PUBLIC_ALLOW_GFW=true`. The official public instance has opted in (render.yaml), accepting that GFW states no terms for its tiles; your own deployment stays off until you set it.
- When all three recent-activity sources are off, `recent_activity` in a check comes back unavailable with that reason, no worker slot is used, and the page hides the alert-days field and the "skip recent activity" box.
- `/docs` and `/redoc` are not served (they load scripts from a public CDN); `/openapi.json` stays.

*Left on*

- **Hansen tree cover loss** (CC BY 4.0, verified), **ESA WorldCover** (CC BY 4.0, verified) and **NASA GIBS imagery**.
- **The EU JRC GFC2020 map.** Its licence is CC BY 4.0 per JRC's `copyright.txt`, which I have not independently verified, and every place that prints the licence now says exactly that. If you need certainty before hosting, send `jrc_baseline: false` in your own clients or confirm with JRC first.

*Also changed*

- The web page sends no tile request to `tile.openstreetmap.org`. The basemap comes from `/v1/web-config`. In public mode the default is the free OpenFreeMap vector basemap (`https://tiles.openfreemap.org/styles/positron`, no key, no signup), drawn by MapLibre GL through `@maplibre/maplibre-gl-leaflet`; the credit "OpenFreeMap © OpenMapTiles Data from OpenStreetMap" is shown on the map. If you set `BASEMAP_URL` it wins and is used as a raster tile template, with your `BASEMAP_ATTRIBUTION`; in that case **you must pick a tile provider whose terms allow your traffic**. If WebGL or the OpenFreeMap style cannot load, the map falls back to a plain background and the page stays usable. The NASA GIBS imagery layers are still offered; check NASA's terms for your traffic.
- Stricter defaults (each can be overridden): 10 requests per minute per client, polygon sides at most 0.25 degree, 10 plots per batch, request body at most 262144 bytes (413 above that). The 429 and 503 messages say that a check takes about 5 to 20 seconds on a cold start and that the server runs only a few at once.
- CORS: no origin is allowed unless `CORS_ORIGINS` lists it. (Outside public mode the default stays `*`.)
- Every response carries `X-Public-Mode: 1`.
- FIRMS and Earthdata tokens are optional and read only on the server; no endpoint returns them.

The per-layer table is in the "Public mode" section of DATA-LICENCES.md.

</details>

<details>
<summary><strong>Docker image details</strong></summary>

The repo has a `Dockerfile` for any container host. It uses a slim Python base pinned by patch tag and digest (`python:3.12.16-slim@sha256:...`, resolved from the Docker Hub registry API on 2026-12-13) and the manylinux wheels of rasterio and shapely (GDAL and GEOS come inside the wheels; the one apt package needed is `libexpat1`), runs as a non-root user (UID 1000), listens on `$PORT` (default 7860, the port Hugging Face Spaces expects), and has a healthcheck on `/health`. No secrets and no `.env` go into the image (`.dockerignore`), and `data/` is created empty. The MCP server is **not** in the image: it speaks stdio and runs on the caller's own machine, so shipping it would only add the `mcp` SDK. The image installs `requirements-docker.txt` (runtime only, no pytest): every direct and transitive dependency is pinned with hashes and installed with `--require-hashes`. `requirements-docker.in` holds the top-level pins and the `uv pip compile` command that regenerates the lock for Python 3.12; the pins are the versions the tests ran on. The app code in the image is owned by root and read-only for the app user, which can write only the tile cache; `LICENSE` and `DATA-LICENCES.md` are copied into the image.

The image was built and smoke-tested on 2026-12-13 for `linux/amd64` (`docker build --platform linux/amd64 .`; the hash lock targets x86_64, so a plain build on an ARM machine fails because there is no matching rasterio wheel in the lock). In that container the page loads, `X-Public-Mode: 1` is set, `/docs` is 404 and a bad request returns the structured error. A first real-plot check failed with a 500 (`libexpat.so.1` missing from the slim image); after adding `libexpat1` the same 123 ha Cross River plot returned a full result with Hansen, WorldCover and JRC in the container.

**Slower first reads.** The image ships no tiles. The first request for an area reads Hansen over HTTP (about 20 s measured on a 2 km plot, see Speed above) and queues a background download to `/app/data/hansen`; later requests for that area are fast until the container is replaced. On a host with little disk, set `HANSEN_AUTOCACHE=0` or a small `HANSEN_CACHE_MAX_MB`. Run one worker only: the rate limit and concurrency cap are in memory.

</details>

<details>
<summary><strong>Hosting notes: Render, Hugging Face Spaces, home Mac, map tiles, GFW tiles</strong></summary>

**Render (free), the route I chose.** Official pages (read 2026-12-13): the free web service needs no payment method, has 512 MB RAM and under one CPU, spins down after 15 minutes without traffic (the next request waits about a minute), and has an ephemeral disk. Render says it may suspend a free service that makes an uncommonly high volume of outbound traffic, with no figure given, and this app reads tiles from other servers, so watch it. I could not find Render's request timeout. `render.yaml` in the repo describes the service: in Render choose New, Blueprint, connect this GitHub repo, and set `PUBLIC_BASE_URL` to the URL it gives you. It starts in public mode. Deployed on 2026-12-13 at https://deforestation-api.onrender.com (free plan, public mode): health OK, `/docs` 404, and a real 123 ha plot in Cross River returned a full result in about 8 seconds, measured from a cold-ish call. `render.yaml` sets `TRUST_PROXY=1` and `CLIENT_IP_HEADER=CF-Connecting-IP`; its comment records that, with these two set, 14 requests with rotating forged `X-Forwarded-For` got 429 after 10 (the forged values were ignored) while a second client on another IP was unaffected, and a forged `CF-Connecting-IP` was rejected with 403 at the edge.

**Hugging Face Spaces.** Create a Docker Space and push this repo; the Space variables are the environment table above, and the keys go in as Secrets. The disk is ephemeral (about 50 GB), so the tile cache does not persist across restarts and every restart is a cold start again. The free tier may put a Space to sleep after about 48 hours idle and the first request then waits for a restart. **Hugging Face's own docs (read 2026-12-13) say creating a Docker Space requires a paid plan, so this is not a free route.** Spaces sits behind a proxy, so set `TRUST_PROXY=1` **and** `TRUSTED_PROXY_HOPS` to the number of proxies in front of the container. That number is a fact about the platform that I have not verified for Hugging Face: check it by sending a request with a forged `X-Forwarded-For: 1.2.3.4` and reading what the app logs or `limits.client_ip` returns (it must be your real address, not `1.2.3.4`). If you cannot confirm the hop count, leave `TRUST_PROXY` off: all callers then share one bucket, which is safe but strict.

**Home Mac behind a tunnel.** Tailscale Funnel has bandwidth limits that are not published, so it is not a fit for heavy traffic. Exposing a personal Mac to the internet has security implications: run the container as a non-admin user, keep `PUBLIC_MODE=true`, do not mount your home folder or `.env` into it, set `TRUST_PROXY=1` (with the right `TRUSTED_PROXY_HOPS`) only behind the tunnel, and keep the machine updated. This is a how-to note, not a security guarantee.

- **Map tiles in public mode: OpenFreeMap.** With `PUBLIC_MODE=true` the page draws the OpenFreeMap vector basemap (https://openfreemap.org, style `positron`; `liberty` and `bright` also exist). Its quick start and terms, read on 2026-12-13, say it is free, needs no registration or API key, has no view limits, and serves vector tiles only. The required credit is "OpenFreeMap © OpenMapTiles Data from OpenStreetMap" and MapLibre shows it on the map. Do not prefetch or bulk download its tiles (the page does not). **The service is run by volunteers and may be discontinued at any time**; if it goes away or blocks you, the page falls back to a plain background (satellite layers and your polygon keep working) and you should set `BASEMAP_URL` and `BASEMAP_ATTRIBUTION` to another provider. It needs WebGL in the visitor's browser. Positron was chosen because its pale grey base should keep the tree cover loss and forest alert overlays readable; `liberty` is more colourful. In public mode those overlays are off unless `PUBLIC_ALLOW_GFW=true`, so the choice was not visually tested against them.
- **Map tiles in a local run.** Without `PUBLIC_MODE` the drawing page loads street tiles from `tile.openstreetmap.org`. OpenStreetMap's tile policy allows that for light use only: the browser sends its own User-Agent and a Referer (the page sets `referrerPolicy` on the tile layer to keep it), the attribution is shown on the map, nothing is prefetched or bulk downloaded, and the server may block heavy use without notice. **A public deployment should use a different tile provider (a hosted one under its own terms, or self-hosted tiles) or accept the risk of being blocked.** With `PUBLIC_MODE=true` the page does not call OpenStreetMap at all. A copy of the page opened from a `file:` address sends no Referer, which does not meet that policy; serve it over http or https.
- **Data layers with open licence questions.** Natural Forests of the World (licence unresolved) and Forest Typology (licence unverified at source, and a beta) are off in public mode unless you set `PUBLIC_ALLOW_NATURAL_FOREST=true` / `PUBLIC_ALLOW_FOREST_TYPOLOGY=true`. The official public instance has set both, an accepted risk, to be revisited when the DeepMind issue https://github.com/google-deepmind/forest_typology/issues/3 is answered. See DATA-LICENCES.md.
- **GFW tiles.** The page and the alert code read `tiles.globalforestwatch.org`, which states no usage terms that I could find. That dependency is an unspecified-terms risk; prefer primary sources if traffic grows. In public mode these reads are off unless `PUBLIC_ALLOW_GFW=true`.

</details>

<details>
<summary><strong>Public API guards, browser security, secret scanning</strong></summary>

**Public API guards.** In-memory, per process, no paid service. Tunable by env: `RATE_LIMIT_PER_MIN` (10 per IP on a public server, 30 otherwise), `MAX_CONCURRENT` (4 running analyses, extra requests get 503), `REQUEST_TIMEOUT_S` (120, then 504), `RECENT_TIMEOUT_S` (30, then recent_activity is marked unavailable, the check still returns), `HANSEN_ATTEMPT_S` (40: one try at the core Hansen read; it is retried once, then the check answers 504 `timeout` or 502 `upstream_unavailable` with `Retry-After`), `LAYER_DEADLINE_S` (25: each comparison layer has this long, in parallel, then it is marked unavailable with a reason and the rest of the check still returns), `TRUST_PROXY=1` with `TRUSTED_PROXY_HOPS` to read the client IP from the right side of `X-Forwarded-For` (only behind a proxy you control; see the environment table above), `MAX_INFLIGHT_PER_IP` (2), `CORS_ORIGINS` (default `*`, none in public mode), and the public-mode switches above. **Rate limits, the in-flight cap and the concurrency slots live in each process's memory, so the container must run exactly one worker** (the Dockerfile does: no `--workers`, no gunicorn; do not set `WEB_CONCURRENCY` above 1). With N workers every limit is N times looser, and a client's hits are split across them. The server logs this at startup, and logs a warning if `WEB_CONCURRENCY` is above 1. Put a shared limiter in front if you need global limits across several processes.

**Browser security.** Every response carries `X-Content-Type-Options: nosniff` and `Referrer-Policy: strict-origin-when-cross-origin`; HTML responses add `X-Frame-Options: DENY`. The referrer policy is the same one the map's tile layer sets, so tile requests still carry an origin `Referer` as OpenStreetMap's tile policy asks. The drawing page also gets a Content-Security-Policy: scripts only from this server (all page code is in files, none inline), images from this server, `data:` and `blob:`, NASA GIBS, the configured basemap origin and, when enabled, the GFW tile host; the report page keeps its own stricter policy. With the OpenFreeMap vector basemap (public mode default) it also allows `connect-src https://tiles.openfreemap.org` (the style, tiles, glyphs and sprite all come from that one host, read from the style JSON on 2026-12-13) and `worker-src blob:` plus `child-src blob:` for MapLibre's tile worker; there is no `unsafe-eval` and no inline script. Leaflet, Leaflet.draw, MapLibre GL JS and the MapLibre Leaflet plugin are served from `web/vendor/` (see its README for versions, licences and checksums), so the page makes no request to a script CDN. The page builds all text with `textContent` and hands Leaflet DOM nodes, never strings, for tooltips, so a plot id from an uploaded file cannot inject markup (a test scans the page for HTML sinks). Manual check: upload a CSV whose id is `<img src=x onerror=alert(1)>`, hover the plot on the map and read the results table; you should see the text, and no alert.

**Secret scanning.** `.gitleaks.toml` extends gitleaks' default rules and allowlists only the three fake token strings in `tests/test_public_mode.py` (path and string must both match); `gitleaks git .` runs clean.

</details>

## For AI agents

The API is built to be read by machines as well as people.

- **`GET /llms.txt`** (also `/.well-known/llms.txt`) is a plain-text brief: endpoints, limits, what the data does and does not prove, attribution. `/.well-known/api-catalog` (RFC 9727) points at `/openapi.json`, which has descriptions, examples, enums and the documented error bodies.
- **`summary`** in every `/v1/check` response is a short paragraph that claims only what the data measured. It never says "deforestation-free" or "compliant"; zero loss reads as "no tree cover loss was detected", and missing alert data reads as "unknown", not "none". Tests enforce this.
- **Errors** keep the old `detail` string and add `error: {code, message, hint}`. Codes are stable: `invalid_input`, `invalid_geometry`, `out_of_coverage`, `area_too_large`, `invalid_years`, `invalid_baseline`, `too_many_plots`, `payload_too_large`, `rate_limited`, `too_many_concurrent`, `server_busy`, `disabled_in_public_mode`, `timeout`, `upstream_unavailable`, `credentials_missing`, `invalid_api_key`, `credits_exhausted`, `billing_not_configured`, `payment_failed`, `not_found`, `internal_error` (any unexpected server fault, always JSON) and `http_error` (other HTTP errors such as 405 with an `Allow` header).
- The web page at `/` links to `/docs` (not in public mode), `/openapi.json` and `/llms.txt` under "Use it from code".

### API keys and prepaid credits (optional)

Anonymous use is unchanged. After the free per-IP limits, an operator can hand out API keys that carry credits: **1 credit = 1 plot checked**.

- **Using a key.** Send `X-API-Key: dfk_...` or `Authorization: Bearer dfk_...`. A valid key is not counted against the per-IP limit; it has its own limit (`KEY_RATE_LIMIT_PER_MIN`, default 120) and may send more plots per batch (`KEYED_MAX_BATCH_PLOTS`, default 50). Unknown or revoked key: 401 `invalid_api_key`. No credits: 402 `credits_exhausted`, body with `credits_remaining` and `buy_url`.
- **Cost.** `/v1/check` is 1 credit; `/v1/check-batch` and `/v1/report` are 1 per plot. Only plots that return `ok` are charged: a plot that fails is refunded. The balance is taken atomically and cannot go below zero. A report served from the short cache is charged like a fresh one. `X-Credits-Remaining` is sent on successful keyed calls. Other endpoints do not charge, but a key with no credits gets 402 there too.
- **Storage.** Only the sha256 of a key and its first 8 characters are stored (sqlite at `KEYS_DB_PATH`, or Postgres, see below); the key itself is shown once and never stored or logged. A `usage` table records one row per successful keyed call: key id, endpoint, plots charged, time. No request body, coordinates or IP. `python scripts/keys.py usage [KEY] [--last N]` prints per key totals and the latest calls.
- **Admin, offline.** `python scripts/keys.py create --credits 500 --label acme`, then `list`, `add-credits KEY N`, `revoke KEY`, `show-balance KEY` (KEY is the id or the prefix).
- **Buying with Paystack** (only when `BILLING_ENABLED=true`; otherwise these routes are 404 and nothing changes). `GET /v1/billing/packs` lists the packs from `BILLING_PACKS`; with none configured it says billing is not configured. `POST /v1/billing/checkout {"email","pack"}` starts a Paystack transaction and returns `authorization_url`, `reference` and a one-time `claim_token` (send a valid key header as well to top that key up instead of making a new one). Paystack calls `POST /v1/billing/webhook`: the `x-paystack-signature` HMAC-SHA512 of the raw body is checked before anything is parsed, then the reference is re-verified with Paystack and its amount and currency must match the pack; each reference is applied once, so replays never credit twice. `POST /v1/billing/claim {"reference","claim_token"}` returns the new key once (`202 pending` until the webhook has arrived, `410` after it was claimed). The reference alone cannot claim: it appears in the callback URL, in Paystack's records and in browser history, so the claim also needs the `claim_token`. The server stores only its sha256, never sends it to Paystack and never logs it; it is shown once, in the checkout response. A wrong token answers `404`, the same as an unknown reference, and does not use up the claim. The page that starts checkout must keep the token (for example `sessionStorage.setItem("claim_token", ...)`) before redirecting to `authorization_url`, and the callback page reads it back and POSTs it with the reference from the URL. A buyer who loses the token cannot claim; the operator can mint a key with `scripts/keys.py`. The old `GET /v1/billing/claim` answers `405`. Set the webhook URL in the Paystack dashboard to `<your server>/v1/billing/webhook`. The key database must survive restarts, so use a persistent disk; Render's free ephemeral disk would lose balances.

- **Buy credits page** (`/buy.html`, files `web/buy.html`, `buy.js`, `buy.css`). A plain page for buyers, no framework and no third-party script. It reads `GET /v1/billing/packs` and shows the packs with the currency the API reports; when billing is off or not configured it only says "Credits are not sold on this server". The buyer enters an email (and optionally an existing key to top up, sent as `X-API-Key`), the page calls `POST /v1/billing/checkout`, keeps `{reference, claim_token}` in `sessionStorage` (never `localStorage`, never the URL) and redirects to Paystack. Back on the page, it `POST`s `/v1/billing/claim`, polls every 5 seconds for up to about 2 minutes while the payment is pending, then shows the new key once with a Copy button, or the credits added on a top-up, and clears the stored token and the query string. A lost token or an already claimed key gets an honest message naming the payment reference. The page is served with the strict same-origin CSP (no inline script) and the map page shows a "Buy credits" link only when `packs.configured` is true. **Set `BILLING_CALLBACK_URL` to the page URL**, for example `https://your-host/buy.html`, so Paystack sends the buyer back to it with `?reference=...&trxref=...`.

### Postgres key store (optional)

On a host with an ephemeral disk (Render free) a sqlite key store loses every balance on redeploy. Set `KEYS_DATABASE_URL` to a libpq connection string and the same store runs on Postgres instead (a Supabase project works); leave it unset and nothing changes (sqlite, as above).

1. In the Supabase SQL editor, once, create a login role with a password you choose: `CREATE ROLE deforestation_api LOGIN PASSWORD '<your password>';`
2. Run [`db/postgres_schema.sql`](db/postgres_schema.sql) as the project owner. It is idempotent. It creates schema `deforestation` with `keys`, `payments` and `usage`, enables row level security on all three, revokes everything from `PUBLIC`, `anon` and `authenticated`, and grants the role only `SELECT`, `INSERT` and `UPDATE`. **Do not add `deforestation` to Supabase's exposed schemas.** The app never creates tables or the schema, and never connects as `postgres`.
3. Set `KEYS_DATABASE_URL` as a secret on the host, for example `postgresql://deforestation_api.<project-ref>:<password>@<pooler-host>:6543/postgres?sslmode=require`. The Supabase pooler (port 6543, transaction mode) works: server-side prepared statements are off. Install `psycopg` (it is in `requirements.txt` and, hash-locked, in `requirements-docker.txt`); it is imported only when the variable is set. **Use `sslmode=verify-full`** in the string (with `sslrootcert=` pointing at the provider's CA certificate) so the server certificate and host name are checked; `sslmode=require` only encrypts. If the string names no `sslmode` (and `PGSSLMODE` is unset) the app connects with `sslmode=require`, never a plaintext connection.
4. Once, as the project owner, cap the role so a flood of requests cannot cost the database more than a small, bounded amount: `ALTER ROLE deforestation_api SET statement_timeout = '5s';` and `ALTER ROLE deforestation_api CONNECTION LIMIT 10;` (also written out in `db/postgres_schema.sql`). The app runs at most 8 store calls at the same time, one connection each, so keep the connection limit above 8.
5. Mint a first key against it: `KEYS_DATABASE_URL=... python scripts/keys.py create --credits 10 --label test`.

Behaviour: one short connection per store call (5 second connect timeout, no pool, to keep one dependency and because the pooler already pools). Store calls run in worker threads, at most 8 at once (`STORE_THREADS` in `deforestation_engine/keys.py`), so a slow database never blocks the event loop; a client address with more than `KEY_FAIL_LIMIT_PER_MIN` (default 20) unknown keys in a minute has its key lookups confined to a 2-thread lane, so guessing cannot take the threads other callers need (a valid key is never refused because of it). Keys with the wrong shape never reach the database and, like every failed key, spend an anonymous rate-limit hit. A payment reference is credited once even if the webhook is replayed at the same moment (the row is locked with `SELECT ... FOR UPDATE`), a balance cannot go below zero (conditional `UPDATE` plus a `CHECK`), and a claim succeeds once. If the database cannot be reached the API answers `502 upstream_unavailable` with no detail; the connection string is never logged or returned. Existing sqlite data is not migrated: start the Postgres store empty, or re-create keys with `scripts/keys.py`.

### MCP server

A stdio [Model Context Protocol](https://modelcontextprotocol.io) server in `mcp_server/`. It needs Python 3.10 or newer and the optional `mcp` SDK; the base API still runs on plain `requirements.txt`.

    python3.13 -m venv .venv-mcp
    .venv-mcp/bin/pip install -r requirements.txt -r requirements-mcp.txt
    .venv-mcp/bin/python -m mcp_server        # speaks MCP on stdin/stdout

Tools (all read-only, they call the same pipeline as `POST /v1/check`, nothing is reimplemented):

| Tool | What it does |
|---|---|
| `check_deforestation` | `bbox` `[min_lon, min_lat, max_lon, max_lat]` or GeoJSON `geometry`, plus `from_year`, `to_year`, `min_canopy`, `include_recent`, `include_jrc`, `include_natural_forest`, `include_forest_typology`, `typology_years`. Returns Hansen loss, the WorldCover baseline, the EU JRC 2020 forest map block, the Natural Forests of the World 2020 block, the Forest Typology v2 beta block (a beta, change not validated), `datasets_disagree`, recent activity and a quotable `summary`. |
| `check_many` | Up to 50 plots at once: `geojson` (FeatureCollection) or `csv` (`id,lat,lon[,radius_m]`), plus the same year and canopy options; points become circles. Returns a combined `summary` (plots checked, plots with loss, plots where the datasets disagree, total loss ha), a quotable `summary_text` and one short row per plot; a failed plot has its own `error`. Recent alerts are off by default here (slow); `include_recent` turns them on. `include_forest_typology` (default true) turns the Forest Typology v2 beta check on or off for every plot. |
| `recent_alerts` | Forest alerts (GFW integrated, RADD, DIST-ALERT as last resort) and FIRMS fires for an area. Unavailable is reported as unavailable, never as zero. |
| `coverage_info` | Datasets and freshness, the regions where alerts were actually tested, limits, and what results do and do not prove. |

Output is compact JSON, capped at about 8000 characters (fire detections are limited to 10, and if still too big the least important detail is dropped and `truncated: true` says so). Bad input comes back as a tool error whose text is JSON with `error.code` and `error.hint`. Tool descriptions state that the data is tree cover loss, not legal deforestation, and not enough alone for EUDR. The stdio server has no per-IP rate limit (it is your own process); the concurrency cap and timeouts still apply, and the live data fetches use your network.

**Claude Desktop** (`claude_desktop_config.json`) and any client that reads an `mcpServers` block:

    {
      "mcpServers": {
        "deforestation": {
          "command": "/ABSOLUTE/PATH/deforestation-api/.venv-mcp/bin/python",
          "args": ["-m", "mcp_server"],
          "env": { "PYTHONPATH": "/ABSOLUTE/PATH/deforestation-api" }
        }
      }
    }

**Claude Code:**

    claude mcp add deforestation -e PYTHONPATH=/ABSOLUTE/PATH/deforestation-api -- /ABSOLUTE/PATH/deforestation-api/.venv-mcp/bin/python -m mcp_server

Optional keys (`FIRMS_MAP_KEY`, `EARTHDATA_TOKEN`) are read from the environment or the gitignored `.env` as for the HTTP API; without them fires and DIST-ALERT report unavailable.

Example prompt: *"Use the deforestation tools on bbox [-62.80, -10.20, -62.79, -10.19] for tree cover loss since 2020. Quote the summary, tell me whether the two datasets agree, and say what this cannot tell me about EUDR."* A good answer reports hectares of tree cover loss, repeats the caveat that it is not legal deforestation, and does not call the plot compliant or clean.

## Data sources and licences

The code is AGPL-3.0-only. The data layers are not: each keeps its own licence. Per-layer wording, what was verified and what was not, and which layers are off on a public instance are in [DATA-LICENCES.md](DATA-LICENCES.md).

| Layer | Source | Freshness |
|---|---|---|
| Tree cover and loss | UMD/Hansen Global Forest Change v1.13, 30 m, 80N to 60S | annual, 2000 to 2025 |
| Forest baseline | ESA WorldCover 2020 v100, 10 m | one 2020 snapshot |
| EUDR reference baseline | EU JRC Global Forest Cover 2020 v4 (GFC2020), about 9.3 m | one snapshot, 31 Dec 2020 cut-off |
| Plantation vs natural forest | Natural Forests of the World 2020 v1.0 (Google DeepMind and WRI), 10 m, probability map, licence unresolved | one model estimate for 2020 |
| Forest type by year (BETA) | Forest Typology (ForTy) v2 beta annual series (Nature Trace, Google DeepMind and WRI), 10 m, probability bands, licence unverified at source | one model estimate per year, 2017 to 2025 |
| Forest alerts (first choice) | GFW integrated alerts (GLAD-L, GLAD-S2, RADD), 10 m, 30N to 30S | daily |
| Forest alerts (second) | RADD radar alerts (WUR), 10 m, humid tropics | about weekly, 6 to 12 day radar revisit |
| Forest alerts (last resort) | NASA OPERA DIST-ALERT (HLS), 30 m | days, needs Earthdata login, unverified |
| Active fires | NASA FIRMS VIIRS NRT, 375 m | near real time (hours) |

Global Forest Watch (WRI) is being renamed Global Nature Watch. The data API this project reads (`data-api.globalforestwatch.org`) and the tile cache are unchanged. Their new AI analysis tool, [Global Nature Watch Horizon](https://horizon.globalnaturewatch.org/), is in preview and is not used by this API; it is linked from the web page for exploring an area further.

### Attribution

- Hansen/UMD/Google/USGS/NASA. Hansen, M. C., et al. 2013. High-Resolution Global Maps of 21st-Century Forest Cover Change. Science 342: 850-53. CC BY 4.0. Changes: clipped to polygons, converted to hectares, re-encoded as COGs.
- Optional baseline: ESA WorldCover 2020 v100. © ESA WorldCover project 2020 / Contains modified Copernicus Sentinel data (2020) processed by ESA WorldCover consortium. Zanaga, D., et al., 2021, https://doi.org/10.5281/zenodo.5571936. CC BY 4.0.
- EU JRC Global Forest Cover 2020 (on by default): Bourgoin et al. (2026), Global map of forest cover 2020, version 4, European Commission JRC, doi:10.2905/JRC.3KATEH8, CC BY 4.0.
- Natural Forests of the World 2020 (on by default, **licence terms unresolved, see DATA-LICENCES.md**): This dataset is produced by Google. Neumann, M., et al. (2025), Natural forests of the world, a 2020 baseline for deforestation and degradation monitoring, Scientific Data 12, 1715, doi:10.1038/s41597-025-06097-z (Google DeepMind and World Resources Institute).
- Forest Typology v2 beta (on by default, **licence UNVERIFIED at source, see DATA-LICENCES.md**): This dataset is produced by Google. Neumann, M., et al. (2026), Global forest typology at 10-meter resolution for forest and land-use monitoring, Scientific Data 13, 1434, doi:10.1038/s41597-026-08299-5. Forest Typology (ForTy) v2 beta, with the year or years used.
- RADD alerts. WUR, accessed through Global Nature Watch. Reiche, J., et al. 2021. Forest disturbance alerts for the Congo Basin using Sentinel-1. Environmental Research Letters, https://doi.org/10.1088/1748-9326/abd0a8. CC BY 4.0.
- Integrated Deforestation Alerts. UMD/GLAD and WUR, accessed through Global Nature Watch. CC BY 4.0. Includes GLAD-L alerts (GLAD/UMD, Hansen et al. 2016, https://doi.org/10.1088/1748-9326/11/3/034008, CC BY 4.0) and GLAD-S2 alerts (GLAD/UMD, Pickens et al. 2020).
- Fires: NASA FIRMS, https://firms.modaps.eosdis.nasa.gov/.
- Last-resort alerts: NASA LP DAAC, OPERA DIST-ALERT-HLS V1, https://doi.org/10.5067/SNWG/OPERA_L3_DIST-ALERT-HLS_V1.001. Contains modified Copernicus Sentinel data (2020-2025).
- Basemap on the drawing page: in public mode OpenFreeMap, © OpenMapTiles, data from OpenStreetMap (ODbL), no key needed, may be discontinued (see the hosting notes). In a local run, © OpenStreetMap contributors (ODbL), light use only.
- Vendored browser libraries (`web/vendor/`): Leaflet 1.9.4 (BSD-2-Clause), Leaflet.draw 1.0.4 (MIT), MapLibre GL JS 5.24.1 (BSD-3-Clause), @maplibre/maplibre-gl-leaflet 0.1.4 (ISC).
- Satellite imagery on the drawing page: NASA Global Imagery Browse Services (GIBS), "We acknowledge the use of imagery provided by services from NASA's Global Imagery Browse Services (GIBS), part of NASA's Earth Science Data and Information System (ESDIS)." NASA does not endorse this project. Overlay tiles of tree cover loss and alerts come from Global Forest Watch (CC BY 4.0, credits above).

`DATA-LICENCES.md` says exactly which licence statements I read on the official pages and which I could not verify (NASA's own data-use pages were unreachable).

<details id="spot-checks-on-real-plots">
<summary><strong>Spot checks on real plots</strong></summary>

Small boxes (about 490 ha unless noted) picked by hand on four continents, canopy 30, 2020 to 2025, with the WorldCover baseline. Reproduce with `scripts/real_plots.py`. These show where the two datasets disagree. They are **not an accuracy measurement**: I have no ground truth for any of these plots. Nigeria is one example among several.

| Plot | Hansen forest 2020 (ha) | WorldCover forest 2020 (ha) | Both (ha) | Hansen loss 2021 to 2025 (ha) |
|---|---|---|---|---|
| Brazil, Rondonia (122 ha box) | 70 | 77 | 57 | 1.6 |
| Brazil, Cerrado savanna | 38 | 71 | 33 | 2.4 |
| Bolivia, Chiquitania dry forest | 471 | 475 | 471 | 0.0 |
| DR Congo, Congo basin | 493 | 496 | 493 | 0.0 |
| Cote d'Ivoire | 248 | 382 | 212 | 3.6 |
| Nigeria, Cross River (Oban hills) | 446 | 486 | 442 | 36.0 |
| Nigeria, Omo Forest Reserve | 402 | 492 | 402 | 10.9 |
| Nigeria, Ondo forest and tree-crop mosaic | 481 | 484 | 479 | 0.5 |
| Nigeria, Osun farmland mosaic | 12 | 144 | 10 | 0.0 |
| Nigeria, northern savanna | 0.5 | 35 | 0 | 0.0 |
| Madagascar, east coast | 30 | 8 | 5 | 0.0 |
| Indonesia, Borneo | 495 | 496 | 495 | 0.0 |
| Indonesia, Sumatra | 319 | 487 | 319 | 104.2 |
| Papua New Guinea | 388 | 291 | 253 | 0.0 |

What the numbers say, and what they do not:

- Where lowland forest is dense and continuous (Congo basin, Bolivia, Borneo, Cross River, Ondo) the two datasets agree within about 10 percent.
- Where they disagree it is mostly in mosaics, savanna and tree-crop country, on every continent: Cerrado (38 against 71 ha), Cote d'Ivoire (248 against 382), Osun (12 against 144), Sumatra (319 against 487). In those boxes WorldCover says more tree cover than Hansen at canopy 30.
- It can go the other way: in the Madagascar and Papua New Guinea boxes Hansen finds more forest than WorldCover (30 against 8 ha, and 388 against 291 ha).
- The Hansen figure depends heavily on the threshold. In the Omo box, forest at 2020 is 489 ha at canopy 10, 402 at 30 and 12 at 50. In the Osun box: 339 at 10, 12 at 30, 1 at 50. Ondo: 486, 481, 401. So for tree crops and mixed farmland a single canopy threshold can change the answer by an order of magnitude.
- I cannot say which dataset is right for these boxes. Neither was checked against ground data or imagery. The large losses (Cross River 36 ha, Sumatra 104 ha) are what the data says, and I did not investigate their cause.
- In most boxes the Hansen loss after 2020 sat inside WorldCover forest, so the WorldCover filter changed little. On a larger deforested Rondonia area (0.2 degree box) it split 545 ha inside and 19 ha outside WorldCover forest, so the filter does matter in some places.
- The Rondonia numbers differ in both directions (Hansen only 13 ha, WorldCover only 20 ha), as expected from different sensors, dates and definitions.

</details>

## Contributing and licence

Improvements are welcome: bug reports, ground-truth checks in regions I have not tested, and pull requests. Read [CONTRIBUTING.md](CONTRIBUTING.md) first.

The code is AGPL-3.0-only (`LICENSE`), Copyright (c) 2026 Abideen Ayinde. Calling the hosted API is free. You can read, run, self-host and change the code. If you run a modified version as a network service, the AGPL requires you to offer your users the source of your changes under the same licence. The datasets keep their own licences ([DATA-LICENCES.md](DATA-LICENCES.md)).
