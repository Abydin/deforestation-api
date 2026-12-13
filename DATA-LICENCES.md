# Data licences and attribution

The code is MIT (see LICENSE). The data it reads is not covered by that licence. Each dataset keeps its own terms.
Checked on 2026-12-12 against the official pages named below. "Verified" means I read the text on the cited page or in the provider's own metadata that day. "Not verified" means the page could not be read or I did not check, so treat it as a to-do before commercial use. This is not legal advice.

## Hansen Global Forest Change v1.13 (2000 to 2025)

- Licence: Creative Commons Attribution 4.0 International (CC BY 4.0). Commercial use is allowed. You must give credit, link the licence and indicate changes. **Verified**, text on the official download page: https://storage.googleapis.com/earthenginepartners-hansen/GFC-2025-v1.13/download.html
- Credit when displayed: "Source: Hansen/UMD/Google/USGS/NASA". **Verified**, same page.
- Citation: Hansen, M. C., et al. 2013. High-Resolution Global Maps of 21st-Century Forest Cover Change. Science 342 (15 November): 850-53. Data: https://glad.earthengine.app/view/global-forest-change. **Verified**, same page.
- Changes made here: pixel counts converted to hectares, restricted to a polygon and a canopy threshold, and the tiles are re-encoded as Cloud Optimized GeoTIFFs (values unchanged). Tiles are cached on this server's disk on first use (bounded by `HANSEN_CACHE_MAX_MB`); that is a private working copy, not a redistribution.

## ESA WorldCover 2020 v100 (baseline, on by default in /v1/check)

- Licence: CC BY 4.0, "free of charge, without restriction of use". **Verified**, https://esa-worldcover.org/en/data-access
- Attribution for a published map: "© ESA WorldCover project 2020 / Contains modified Copernicus Sentinel data (2020) processed by ESA WorldCover consortium". **Verified**, same page.
- Citation: Zanaga, D., et al., 2021. ESA WorldCover 10 m 2020 v100. https://doi.org/10.5281/zenodo.5571936. **Verified**, same page.
- Tiles are read from the public AWS bucket esa-worldcover (eu-central-1). The bucket path pattern was checked by reading real tiles; the bucket terms page was not read separately. **Not verified.**

## EU JRC Global Forest Cover 2020 v4 (GFC2020, EUDR reference map, on by default in /v1/check)

- Licence: CC BY 4.0. Attribution string used verbatim in every `jrc_gfc2020` block, report and `llms.txt`: "Bourgoin et al. (2026), Global map of forest cover 2020, version 4, European Commission JRC, doi:10.2905/JRC.3KATEH8, CC BY 4.0". The licence and the attribution text come from the research brief dated 2026-12-13; I did not re-read the JRC data page myself, so treat them as **Not verified** by me until you have looked at https://forobs.jrc.ec.europa.eu/GFC and the doi.
- Read from the single global Cloud Optimized GeoTIFF on the JRC open data server (`jeodpp.jrc.ec.europa.eu/ftp/jrc-opendata/FOREST/GFC2020/LATEST/single-cog/`). About 38 GB; it is never downloaded, only the window a plot needs is read with HTTP range requests, and nothing is cached or redistributed. **Verified** by reading the file header on 2026-12-13: EPSG:4326, one uint8 band (1 = forest), pixel 1/12000 degree, origin 180W 80N, extent to 60S, 1024 pixel tiles. The server's terms for automated reads were not read. **Not verified.**
- Changes made here: pixels counted inside a polygon, 3x3 JRC pixels combined onto the Hansen grid, converted to hectares. Large plots are read with area averaging (the response says `decimated_read`).
- JRC's own known issues, repeated in every block: forest is overestimated in smallholder oil palm, cocoa agroforestry and coffee; plantations and orchards can be mistaken for forest; recently burned or clear-cut forest may be missed; weaker in tropical dry forest and on steep slopes. It is a reference for risk assessment, not legal proof.

## Natural Forests of the World 2020 v1.0 (Google DeepMind and WRI, plantation check, on by default in /v1/check)

**LICENCE STATUS: UNRESOLVED. Public hosting needs the licence clarified with the authors first.** The sources disagree, so this repository does not claim CC BY 4.0 for this layer anywhere in the product output; every block, report and `llms.txt` says "Licence terms unresolved, see DATA-LICENCES.md". Read on 2026-12-13:

- The dataset README (https://github.com/google-deepmind/forest_typology/blob/main/natural_forests/README.md), section "Data access", says: "The dataset is openly available for research and non-commercial use." **Verified** (read the file).
- The same README, section "License and disclaimer", says: "Copyright 2025 DeepMind Technologies Limited. All non-software materials are licensed under the Creative Commons Attribution 4.0 International License (CC-BY)." The repository-level README carries the identical paragraph. **Verified.** So one README says both "non-commercial" and "CC-BY".
- The paper (Neumann et al. 2025, Data Records section, https://www.nature.com/articles/s41597-025-06097-z) says: "The dataset is licensed under the Creative Commons Attribution 4.0 International License (CC BY 4.0)." **Verified.**
- The Figshare+ record metadata (https://doi.org/10.25452/figshare.plus.28881731, read through api.figshare.com/v2/articles/28881731) lists the licence as "CC BY 4.0". **Verified** (metadata only).
- The Earth Engine catalog page says in its Terms of Use: "This dataset is licensed under CC-BY 4.0 and requires the following attribution: "This dataset is produced by Google"", and in its description "CC-BY 4.0 ShareAlike and requires attribution to Google". ShareAlike is not part of CC BY 4.0, so that page contradicts itself. **Verified** (read the page).
- Net: four places say CC BY 4.0, one sentence in the README says "research and non-commercial use", and one page adds ShareAlike. Whether commercial use is allowed is **not settled by what is published**. Ask the authors (the Earth Engine page lists nature-trace@google.com) before public or commercial hosting, and record their answer here.
- Attribution used verbatim in every `natural_forest_2020` block, report and `llms.txt`: "This dataset is produced by Google. Neumann, M., et al. (2025), Natural forests of the world, a 2020 baseline for deforestation and degradation monitoring, Scientific Data 12, 1715, doi:10.1038/s41597-025-06097-z (Google DeepMind and World Resources Institute). Licence terms unresolved, see DATA-LICENCES.md." The attribution phrase comes from the Earth Engine catalog; the citation from the dataset README. **Verified.**
- **Switch:** set `NATURAL_FOREST_ENABLED=false` in the server environment to turn the layer off. It is read on every request. Default is on, for local use. When off, no data is read and the block says so with `available: false`. Do this on any public deployment until the licence is clarified.
- Data access: public Google Cloud Storage bucket `gs://forest_typology/natural_forest_2020_v1_0`, 37,166 Cloud Optimized GeoTIFFs. **Verified** that anonymous listing and anonymous range reads work and that the bucket is not Requester Pays (an unauthenticated range read of a tile returned the bytes with no billing project). Nothing is downloaded or redistributed: only the window a plot needs is read. The bucket's terms for automated reads were not read. **Not verified.**
- Layout and grid (the bucket has no manifest): **Verified** by reading headers. Tiles are named `raster_<UTM zone><MGRS latitude band>_10_<row>_<col>.tif`, each zone and band cut into a 10 x 10 grid, in the zone's own UTM projection (EPSG:326xx or 327xx), 10 m pixels, uint8, nodata 255, values 0 to 250. The cut lines are rounded to 512 pixel blocks so tile sizes differ; `app/natural_forest_index.json` records every tile's edges and was built by `scripts/build_natural_forest_index.py`, which also spot checks random tiles against their own headers.
- Method: probability divided by 250, natural forest at 0.52 or more (the authors' recommendation, 92 percent overall accuracy in their global validation, the paper's Table 4; the threshold favours few false natural-forest calls over catching all natural forest). Fixed here, reported in each block.
- Changes made here: pixels resampled from UTM to the 1/12000 degree grid, 3x3 sub-pixels combined onto the Hansen grid, counted inside a polygon, converted to hectares. Large plots are read from overviews with area averaging (the response says `decimated_read`).
- The authors' own limits, repeated in every block: shaded tree crops such as West African cocoa agroforestry and smallholder mosaics can be hard to tell from natural forest, mostly in Southeast Asia and Latin America; planted forests and orchards can be hard to separate from naturally regenerating forest; sparse trees and trees near settlements are often not predicted as natural forest; accuracy is best in the Americas and Asia and lower in Europe, Africa and Oceania. It is a model-based probability map for 2020, not legal proof, and not an EUDR forest definition.

## Copernicus Sentinel data (inside WorldCover and DIST-ALERT)

- EU law gives free, full and open access to Copernicus Sentinel data and service information without warranty. Where you communicate or distribute it, you must name the source: "Contains modified Copernicus Sentinel data [Year]". **Verified**, European Commission legal notice: https://sentinels.copernicus.eu/documents/247904/690755/Sentinel_Data_Legal_Notice (published 2016, the page itself is old; I did not check for a newer notice).
- OPERA DIST-ALERT metadata says the product "contains modified Copernicus Sentinel data (2020-2025)". **Verified**, NASA CMR collection record.

## GFW integrated alerts, RADD, GLAD-L and GLAD-S2 (forest alerts, no login)

Read from the public Global Forest Watch tile cache (`tiles.globalforestwatch.org`) and data API (`data-api.globalforestwatch.org`), without a key or an account. Licence and credit text below are from the GFW data API metadata for each dataset, read on 2026-12-12 (`/dataset/<name>`). **Verified** that the metadata says so; I did not read a separate terms page.

- **RADD alerts.** Licence CC BY 4.0 (https://creativecommons.org/licenses/by/4.0/). Credit when displayed: `Source: "RADD alerts". WUR, accessed through Global Nature Watch on [date]`. Cite: Reiche, J., Mullissa, A., Slagter, B., Gou, Y., Tsendbazar, N.E., Braun, C., Vollrath, A., Weisse, M.J., Stolle, F., Pickens, A., Donchyts, G., Clinton, N., Gorelick, N., Herold, M. 2021. Forest disturbance alerts for the Congo Basin using Sentinel-1. Environmental Research Letters. https://doi.org/10.1088/1748-9326/abd0a8. Sentinel-1 radar, 10 m, humid tropical forest.
- **Integrated deforestation alerts** (GLAD-L, GLAD-S2 and RADD combined, daily, 30N to 30S). Licence CC BY 4.0. Credit when displayed: `Source: "Integrated Deforestation Alerts". UMD/GLAD and WUR, accessed through Global Nature Watch on [date]`. The three source systems are cited under their own entries.
- **GLAD-L alerts** (Landsat, 30 m). Licence CC BY 4.0. Credit: `Source: "GLAD-L alerts". GLAD/UMD, accessed through Global Nature Watch on [date]`. Cite: Hansen, M.C., Krylov, A., Tyukavina, A., Potapov, P.V., Turubanova, S., Zutta, B., Ifo, S., Margono, B., Stolle, F., Moore, R. 2016. Humid tropical forest disturbance alerts using Landsat data. Environmental Research Letters 11 (3). https://doi.org/10.1088/1748-9326/11/3/034008.
- **GLAD-S2 alerts** (Sentinel-2, 10 m, Amazon basin primary forest only). Licence CC BY 4.0 per the same metadata. Credit: `Source: "GLAD-S2 alerts". GLAD/UMD, accessed through Global Nature Watch on [date]`. Cite: Pickens, A.H., Hansen, M.C., Adusei, B., Potapov, P. 2020. Sentinel-2 Forest Loss Alert. Global Land Analysis and Discovery (GLAD), University of Maryland.
- Changes made here: PNG tile pixels decoded to dates and confidence, counted inside a polygon and converted to hectares. The pixel decoding follows GFW's published front-end decoder; see `app/gfwalerts.py`.
- `tests/fixtures/gfw_integrated_z14_borneo.png` is one real 1 KB tile of the integrated alerts (version v20261212), kept to test the decoder. It falls under the same CC BY 4.0 terms.
- **Not verified:** GFW's usage terms for automated or high-volume reads of the tile cache. The tile cache worked without a key on 2026-12-12; the data API's query endpoints do ask for a key and this project does not use them. Requests send a generic User-Agent and no personal details. If this API gets real traffic, read GFW's terms or ask them first.
- **Not verified:** the exact meaning of the blue channel (confidence) and the alpha bits (per-system flags). The day encoding (`red * 255 + green`, days since 2014-12-31) was checked against GFW's decoder source and against the data; the rest comes from the decoder source alone.

## NASA FIRMS active fires

- Provider metadata for the related VIIRS NRT fire collections (NASA CMR, e.g. VJ214IMGTDL_NRT) says use constraints "None", free and open data, with a pointer to the LANCE disclaimer. **Verified** from CMR (https://cmr.earthdata.nasa.gov/search/collections.umm_json?keyword=VIIRS%20active%20fire%20NRT).
- The LANCE disclaimer page and NASA's Earthdata data-use policy page both returned HTTP 403 to this machine. **Not verified**: the exact citation wording NASA requests. Until read, credit it as "NASA FIRMS" with a link to https://firms.modaps.eosdis.nasa.gov/ and cite the specific VIIRS product used.
- The MAP_KEY is free but personal. Do not publish it, and do not hand it to third parties. The server keeps it in an env var or a gitignored .env.
- Source default is VIIRS_NOAA21_NRT. VIIRS_SNPP_NRT stopped updating on 2026-11-02 in the FIRMS data_availability API.

## OPERA DIST-ALERT (HLS)

- Provider metadata lists the licence link as NASA's Earthdata data use policy, and says extra usage constraints are in Section 5 of the product ATBD. **Verified** from CMR that these pointers exist. **Not verified**: the text of either (the Earthdata page returned 403 and I did not read the ATBD).
- DOI: 10.5067/SNWG/OPERA_L3_DIST-ALERT-HLS_V1.001, publisher NASA LP DAAC (from CMR).
- Data files need an Earthdata login. Search (CMR) is public. Verified by an anonymous request, which was redirected to urs.earthdata.nasa.gov.
- `/v1/check` queries FIRMS on every call unless `recent_activity` is false, and DIST-ALERT only when neither GFW alert source returned data for the region (or when `alert_source` names it). One server key and one Earthdata token then serve all callers. That is the shared-account case below, and it is **not verified** as allowed.
- Each person who uses the integration should use their own Earthdata account and token. Do not share one account behind a public service without checking NASA's terms. **Not verified.**

## OpenStreetMap basemap (drawing page)

- Data licence ODbL; the page shows "© OpenStreetMap contributors" bottom right. **Verified**, https://operations.osmfoundation.org/policies/tiles/
- The tile server is for light use. Heavy use, bulk download and missing attribution can get you blocked. If this page gets real traffic, switch to a hosted tile provider or self-hosted tiles. **Verified**, same page.

## Satellite imagery on the drawing page (basemap switcher)

The street map is OpenStreetMap (above). Satellite imagery comes from one source, NASA GIBS. Three others were read and rejected. Every page below was read on 2026-12-12.

- **NASA GIBS (Global Imagery Browse Services), used.** Layers: `VIIRS_NOAA21_CorrectedReflectance_TrueColor` and `MODIS_Aqua_CorrectedReflectance_TrueColor` (daily true colour, about 250 m), and `HLS_S30_Nadir_BRDF_Adjusted_Reflectance` (Sentinel-2 at 30 m, patchy). Tiles are loaded by the visitor's browser straight from `gibs.earthdata.nasa.gov`, with no key and no account; nothing is proxied or stored here.
  - Terms. GIBS documentation: "NASA promotes full and open sharing of data" and asks that clients add this acknowledgment: "We acknowledge the use of imagery provided by services from NASA's Global Imagery Browse Services (GIBS), part of NASA's Earth Science Data and Information System (ESDIS)." **Verified**, https://raw.githubusercontent.com/nasa-gibs/gibs-api-docs/main/docs/index.md (source of https://nasa-gibs.github.io/gibs-api-docs/, section "Data Use Guidance and Acknowledgements"). The page shows that sentence in the map attribution and in the data note.
  - NASA content generally is not subject to copyright in the United States and may be used, commercially too, as long as NASA is acknowledged as the source and no NASA endorsement is implied. **Verified**, https://www.nasa.gov/nasa-brand-center/images-and-media/ ("COMMERCIAL USE": must not explicitly or implicitly convey NASA's endorsement). The page says NASA does not endorse this site.
  - **Not verified:** NASA's Earthdata data-use policy page (https://www.earthdata.nasa.gov/engage/open-data-services-software-policies, linked from the GIBS page) returned HTTP 403 to this machine, so its text was not read. GIBS publishes no rate limit or terms for heavy tile traffic that I could find. The imagery is the visitor's browser talking to NASA, but a busy public site should read that policy.
  - Freshness caveats found while testing: GIBS has no MODIS Terra imagery after 2026-12-02 and no VIIRS Suomi NPP after 2026-11-02, so those layers are not offered; HLS Sentinel-2 tiles exist only on some dates in some places (most days return an empty tile).
- **Esri World Imagery, rejected.** The item page says "This work is licensed under the Esri Master License Agreement", and Esri's own terms summary (https://www.esri.com/content/dam/arcgisonline/docs/tou_summary.pdf, linked from the item) says use requires Esri software or an ArcGIS Online subscription and prohibits harvesting or redistributing basemap tiles. Not a free open licence for this site. **Verified**, https://www.arcgis.com/home/item.html?id=10df2279f9684e4a9f6a7f08febac2a9
- **EOX Sentinel-2 cloudless (s2maps.eu), rejected.** EOX's licence summary: free only for non-commercial use under CC BY-NC-SA 4.0, and "web services and commercial dashboards" need a paid commercial licence. **Verified**, https://cloudless.eox.at/documentation/license
- **Copernicus Data Space, Planet NICFI, Google, Bing and Mapbox imagery:** not used. They need an account or a key, or restrict use to non-commercial; I did not read their terms, so no verdict beyond that.

## Map overlays on the drawing page (tree cover loss and forest alerts)

- Tiles are loaded by the browser from `tiles.globalforestwatch.org`, and the page decodes the encoded colour channels on a canvas to paint them (decoder in `web/overlays.js`; the same encoding `app/gfwalerts.py` reads).
- **Tree cover loss** (`umd_tree_cover_loss` v1.13, the Hansen/UMD GFC 2000 to 2025 data): CC BY 4.0, credit "Hansen et al., 2013 ... Accessed through Global Nature Watch". **Verified** from the GFW data API metadata, https://data-api.globalforestwatch.org/dataset/umd_tree_cover_loss (read 2026-12-12). Same licence as the Hansen entry above.
- **Alerts** (`gfw_integrated_alerts`, `wur_radd_alerts`): CC BY 4.0, see the GFW alerts entry above.
- **Not verified:** the GFW terms for loading their tile cache from a third-party web page. The tiles answer cross-origin requests (`access-control-allow-origin: *`) and need no key, which is not the same as a stated permission. Read GFW's terms before real traffic.
- Known limits, measured 2026-12-12: the loss tile bytes are identical for every `implementation=tcd_NN` value, so the layer is not filtered by canopy density and shows loss on every pixel that had tree cover in 2000 (about 15 percent of loss pixels in one tested tile had under 30 percent canopy). At low zoom the tiles are aggregated. The page says so.
